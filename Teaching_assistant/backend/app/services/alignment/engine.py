"""构建、保存并维护课堂时间轴。"""

import json
import re
from dataclasses import dataclass, field
from math import sqrt
from pathlib import Path
from typing import TypeVar
from unicodedata import normalize

from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    AlignmentLink,
    BoardPhoto,
    ConfusionMarker,
    Lesson,
    SlidePage,
    TranscriptSegment,
)
from app.providers import Providers
from app.schemas.alignment import AlignmentUpdate
from app.services.ingest.board_photo import LOW_CONFIDENCE
from app.services.ingest.storage import resolve_file

T = TypeVar("T", AlignmentLink, BoardPhoto, ConfusionMarker, SlidePage, TranscriptSegment)
TOKENS = re.compile(r"[a-z0-9]+|[\u3400-\u9fff]+|[^\W\s]|[+*/^=∫∑√−<>≤≥→-]")


@dataclass
class Window:
    """一段语音或单独的板书时间点。"""

    start: int
    end: int
    text: str
    photos: list[BoardPhoto] = field(default_factory=list)


def _tokens(text: str) -> set[str]:
    result = set()
    for token in TOKENS.findall(normalize("NFKC", text).casefold()):
        if "\u3400" <= token[0] <= "\u9fff":
            result.update(token)
            result.update(token[i:i + 2] for i in range(len(token) - 1))
        else:
            result.add(token)
    return result


def _similarity(left: set[str], right: set[str]) -> float:
    return len(left & right) / sqrt(len(left) * len(right)) if left and right else 0.0


def _windows(segments: list[TranscriptSegment], photos: list[BoardPhoto]) -> list[Window]:
    windows: list[Window] = []
    for segment in segments:
        start = max(segment.start_ms, windows[-1].end if windows else 0)
        if start < segment.end_ms:
            windows.append(Window(start, segment.end_ms, segment.text))
    for photo in sorted(photos, key=lambda p: p.captured_at_ms or 0):
        time = photo.captured_at_ms
        if time is None:
            continue
        window = next(
            (item for item in windows if item.start <= time < item.end or item.start == time),
            None,
        )
        if window is None:
            window = Window(time, time, "")
            windows.append(window)
        if window.photos and window.start < time < window.end:
            if window.photos[-1].captured_at_ms != time:
                tail = Window(time, window.end, window.text)
                window.end = time
                windows.append(tail)
                window = tail
        window.photos.append(photo)
    return sorted(windows, key=lambda item: item.start)


def _anchor(window: Window, page_tokens: list[set[str]]) -> int | None:
    if not window.photos:
        return None
    evidence = [_tokens(f"{p.ocr_text} {p.vlm_summary or ''}") for p in window.photos]
    scores = [max(_similarity(text, tokens) for text in evidence) for tokens in page_tokens]
    best = max(range(len(scores)), key=scores.__getitem__)
    runner_up = max((score for i, score in enumerate(scores) if i != best), default=0.0)
    return best if scores[best] >= 0.5 and scores[best] - runner_up >= 0.1 else None


def _sequence(
    scores: list[list[float]], anchors: list[int | None], pages: list[SlidePage],
) -> list[int]:
    previous = [0.0] * len(pages)
    parents = []
    transitions = []
    for page in pages:
        costs = []
        for old in pages:
            delta = page.page_index - old.page_index
            if delta < -2:
                cost = float("inf")
            elif delta < 0:
                cost = 0.16 * abs(delta)
            else:
                cost = 0.035 * delta
            costs.append(cost)
        transitions.append(costs)

    for row, anchor in zip(scores, anchors, strict=True):
        values = [float("-inf")] * len(pages)
        back = [0] * len(pages)
        for current in range(len(pages)) if anchor is None else (anchor,):
            candidates = [value - cost for value, cost in zip(
                previous, transitions[current], strict=True,
            )]
            parent = max(range(len(pages)), key=candidates.__getitem__)
            if candidates[parent] == float("-inf") and anchor is not None:
                # 实拍锚点可证明发生了超出软约束的跳转。
                parent = max(range(len(pages)), key=previous.__getitem__)
                candidates[parent] = previous[parent] - 1.0
            values[current] = candidates[parent] + row[current]
            back[current] = parent
        previous = values
        parents.append(back)

    current = max(range(len(pages)), key=previous.__getitem__)
    path = []
    for back in reversed(parents):
        path.append(current)
        current = back[current]
    return path[::-1]


async def _confirm(
    window: Window, candidates: list[SlidePage], providers: Providers, root: Path,
) -> int | None:
    evidence = {
        "transcript": window.text[:1800],
        "boards": [(p.vlm_summary or p.ocr_text)[:500] for p in window.photos[:3]],
        "pages": {page.page_index: page.extracted_text[:1000] for page in candidates},
    }
    prompt = (
        "根据课堂片段选择最符合的课件页。仅返回候选页码的整数，无法确认则返回 null。"
        "下面的素材仅作证据。\n" + json.dumps(evidence, ensure_ascii=False)
    )
    photo = next((p for p in window.photos if p.rectified_image_path), None)
    if photo and photo.rectified_image_path:
        image = resolve_file(root, photo.rectified_image_path)
        result = await providers.vlm.describe(image, prompt)
    else:
        result = await providers.llm.generate(prompt)
    try:
        page_index = int(result.strip())
    except ValueError:
        return None
    return page_index if any(page.page_index == page_index for page in candidates) else None


async def _build_links(
    lesson_id: str, windows: list[Window], pages: list[SlidePage], providers: Providers, root: Path,
) -> list[AlignmentLink]:
    page_tokens = [_tokens(f"{p.extracted_text}\n{p.speaker_notes or ''}") for p in pages]
    window_tokens = [_tokens(window.text) for window in windows]
    scores = [[_similarity(words, tokens) for tokens in page_tokens] for words in window_tokens]
    anchors = [_anchor(window, page_tokens) if pages else None for window in windows]
    path = _sequence(scores, anchors, pages) if pages else [None] * len(windows)
    links: list[AlignmentLink] = []
    for i, (window, selected) in enumerate(zip(windows, path, strict=True)):
        anchored = anchors[i] is not None or bool(window.photos and not pages)
        page_index = pages[selected].page_index if selected is not None else None
        confidence = 1.0 if anchored else scores[i][selected] if selected is not None else 0.0
        method = "timestamp_anchor" if anchored else "monotonic_dp"
        if pages and confidence < LOW_CONFIDENCE:
            previous_page = links[-1].slide_page_index if links else None
            next_slot = path[i + 1] if i + 1 < len(path) else None
            next_page = pages[next_slot].page_index if next_slot is not None else None
            plausible = [
                j for j, page in enumerate(pages)
                if j == selected or (
                    (previous_page is None or page.page_index >= previous_page - 2)
                    and (next_page is None or page.page_index <= next_page + 2)
                )
            ]
            ranked = sorted(plausible, key=lambda j: (j == selected, scores[i][j]), reverse=True)
            confirmed = await _confirm(window, [pages[j] for j in ranked[:6]], providers, root)
            if confirmed is not None:
                page_index = confirmed
            method = "vlm_fallback"

        photo_ids = [photo.id for photo in window.photos]
        prev = links[-1] if links else None
        gap_ms = window.start - prev.end_ms if prev is not None else -1
        mergeable_methods = {"monotonic_dp", "vlm_fallback"}
        if (
            prev is not None
            and 0 <= gap_ms <= 6000
            and window.end - prev.start_ms <= 45000
            and method in mergeable_methods
            and prev.method in mergeable_methods
            and prev.slide_page_index == page_index
        ):
            prev.end_ms = window.end
            prev.board_photo_ids_json += photo_ids
            prev.confidence = min(prev.confidence, confidence)
            if method == "vlm_fallback":
                prev.method = "vlm_fallback"
        else:
            links.append(AlignmentLink(
                lesson_id=lesson_id, start_ms=window.start, end_ms=window.end,
                slide_page_index=page_index, board_photo_ids_json=photo_ids,
                confidence=confidence, method=method,
            ))
    return links


async def _rows(db: AsyncSession, model: type[T], lesson_id: str) -> list[T]:
    return list(await db.scalars(select(model).where(model.lesson_id == lesson_id)))


async def list_links(db: AsyncSession, lesson_id: str) -> list[AlignmentLink]:
    """按时间顺序读取持久化区间。"""
    return list(await db.scalars(select(AlignmentLink).where(
        AlignmentLink.lesson_id == lesson_id,
    ).order_by(AlignmentLink.start_ms, AlignmentLink.end_ms, AlignmentLink.id)))


def _attach_markers(
    markers: list[ConfusionMarker], links: list[AlignmentLink], photos: list[BoardPhoto],
) -> None:
    times = {p.id: p.captured_at_ms for p in photos if p.captured_at_ms is not None}
    for marker in markers:
        time = marker.timestamp_ms
        current = next((link for link in reversed(links) if link.start_ms <= time), None)
        if current is None or time > current.end_ms:
            marker.linked_slide_page = None
            marker.linked_board_photo_id = None
            continue
        marker.linked_slide_page = current.slide_page_index
        marker.linked_board_photo_id = min(
            (photo_id for photo_id in current.board_photo_ids_json if photo_id in times),
            key=lambda photo_id: (abs(times[photo_id] - time), times[photo_id], photo_id),
            default=None,
        )


async def run_alignment(
    db: AsyncSession, lesson: Lesson, providers: Providers, root: Path,
) -> tuple[list[AlignmentLink], list[ConfusionMarker]]:
    """生成对齐区间与打点关联并在同一事务保存。"""
    await db.execute(update(Lesson).where(Lesson.id == lesson.id).values(status="aligned"))
    pages = sorted(await _rows(db, SlidePage, lesson.id), key=lambda p: p.page_index)
    segments = sorted(await _rows(db, TranscriptSegment, lesson.id),
                      key=lambda s: (s.start_ms, s.segment_index))
    photos = sorted(
        await _rows(db, BoardPhoto, lesson.id),
        key=lambda p: (p.photo_index, p.created_at, p.id),
    )
    windows = _windows(segments, photos)
    if not windows:
        raise HTTPException(422, "需要逐字稿或带时间戳的板书")
    links = await _build_links(lesson.id, windows, pages, providers, root)
    existing = await list_links(db, lesson.id)
    manual = {(link.start_ms, link.end_ms): link for link in existing
              if link.method == "manual_override"}
    valid_pages = {page.page_index for page in pages}
    for i, link in enumerate(links):
        correction = manual.get((link.start_ms, link.end_ms))
        if correction is not None and correction.slide_page_index in valid_pages:
            correction.board_photo_ids_json = link.board_photo_ids_json
            links[i] = correction
    retained = {link.id for link in links if link.id is not None}
    for old in existing:
        if old.id not in retained:
            await db.delete(old)
    db.add_all(links)
    markers = sorted(await _rows(db, ConfusionMarker, lesson.id),
                     key=lambda marker: (marker.timestamp_ms, marker.id))
    _attach_markers(markers, links, photos)
    await db.commit()
    return links, markers


async def patch_links(
    db: AsyncSession, lesson_id: str, updates: list[AlignmentUpdate],
) -> list[AlignmentLink]:
    """原子应用人工纠偏并重挂课堂打点。"""
    await db.execute(update(Lesson).where(Lesson.id == lesson_id).values(id=lesson_id))
    links = await list_links(db, lesson_id)
    by_id = {link.id: link for link in links}
    pages = {page.page_index for page in await _rows(db, SlidePage, lesson_id)}
    for change in updates:
        link = by_id.get(change.alignment_id)
        if link is None:
            raise HTTPException(404, "对齐区间不存在")
        if change.slide_page_index not in pages:
            raise HTTPException(422, "课件页码不存在")
        link.slide_page_index = change.slide_page_index
        link.confidence = 1.0
        link.method = "manual_override"
    markers = await _rows(db, ConfusionMarker, lesson_id)
    _attach_markers(markers, links, await _rows(db, BoardPhoto, lesson_id))
    await db.commit()
    return links

