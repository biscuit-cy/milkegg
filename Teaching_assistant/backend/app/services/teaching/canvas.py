"""统一电子黑板画布笔迹生成与学生笔迹摘要工具。"""

from __future__ import annotations

import re
from typing import Literal

from app.schemas.actions import (
    CanvasBox,
    CanvasPoint,
    CanvasStroke,
    TeachingAction,
    WhiteboardDrawAction,
    WhiteboardDrawPayload,
)

_TEACHER_COLOR = "#f4f6f0"
_EXPANSION_COLOR = "#7cc4fa"
_EXPANSION_ACCENT = "#a5d4ff"
_TEACHER_ACCENT = "#d9e2ec"

_SLOT_COUNT = 5
_SLOT_TOP = 0.06
_SLOT_STEP = 0.162

_TOOL_LABELS = {
    "pen": "自由画笔",
    "line": "直线",
    "arrow": "箭头",
    "rect": "矩形框",
    "circle": "圆形",
    "axes": "坐标系",
    "text": "文字标注",
    "latex": "公式块",
}

_AXES_HINT_RE = re.compile(r"坐标系|坐标轴|图像|曲线|函数|抛物线|正弦|余弦|极限|积分|导数|切线")
_CIRCLE_HINT_RE = re.compile(r"单位圆|圆周|圆形|椭圆|半径|圆")
_ARROW_HINT_RE = re.compile(r"区间|数轴|分段|指针|箭头|步长|指向|地址")


def _clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return round(max(low, min(high, value)), 4)


def _clamp_duration(duration_ms: int) -> int:
    return max(350, min(1100, duration_ms))


def _safe_group(group_id: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "_", group_id.strip())
    return cleaned[:48] or "default"


def _stroke_id(group_id: str, slot_index: int, seq: int) -> str:
    return f"ai_{_safe_group(group_id)}_{slot_index}_{seq}"[:128]


def _colors_for(
    source_type: Literal["teacher_original", "ai_expansion"],
    *,
    branch: bool,
) -> tuple[str, str]:
    if branch or source_type == "ai_expansion":
        return _EXPANSION_COLOR, _EXPANSION_ACCENT
    return _TEACHER_COLOR, _TEACHER_ACCENT


def _slot_base_y(slot_index: int) -> float:
    slot = max(0, slot_index) % _SLOT_COUNT
    return _clamp(_SLOT_TOP + slot * _SLOT_STEP, 0.06, 0.74)


def _curve_points(x0: float, y0: float, w: float, h: float) -> list[CanvasPoint]:
    samples = 7
    points: list[CanvasPoint] = []
    for idx in range(samples):
        t = idx / (samples - 1)
        px = _clamp(x0 + w * (0.12 + 0.76 * t))
        # 单调光滑上升弧线，直观示意函数趋势。
        py = _clamp(y0 + h * (0.78 - 0.56 * (t**1.35)))
        points.append(CanvasPoint(x=px, y=py))
    return points


def payload_to_strokes(
    payload: WhiteboardDrawPayload,
    *,
    source_type: Literal["teacher_original", "ai_expansion"],
    slot_index: int = 0,
    branch: bool = False,
) -> list[CanvasStroke]:
    """将结构化白板指令确定性转换为统一 CanvasStroke 序列。"""
    if payload.op == "clear":
        return []

    primary, accent = _colors_for(source_type, branch=branch)
    group_id = payload.group_id or "default"
    base_y = _slot_base_y(slot_index)
    strokes: list[CanvasStroke] = []

    def add_stroke(**kwargs: object) -> None:
        seq = len(strokes)
        strokes.append(
            CanvasStroke(
                stroke_id=_stroke_id(group_id, slot_index, seq),
                author="ai_teacher",
                group_id=group_id,
                locked=True,
                **kwargs,  # type: ignore[arg-type]
            )
        )

    caption = (payload.caption or "").strip()
    text = (payload.text or "").strip()
    latex = (payload.latex or "").strip()

    if payload.op == "append_latex":
        formula_y = base_y
        if caption:
            add_stroke(
                tool="text",
                color=accent,
                width=2.0,
                box=CanvasBox(x=0.06, y=base_y, w=0.86, h=0.038),
                text=caption[:120],
                duration_ms=_clamp_duration(380 + min(260, len(caption) * 14)),
            )
            formula_y = _clamp(base_y + 0.044, 0.06, 0.78)
        formula_value = latex or text or caption or "y = f(x)"
        add_stroke(
            tool="latex",
            color=primary,
            width=2.4,
            box=CanvasBox(x=0.08, y=formula_y, w=0.82, h=0.078),
            latex=formula_value,
            duration_ms=_clamp_duration(620 + min(420, len(formula_value) * 12)),
        )
        line_y = _clamp(formula_y + 0.084, 0.08, 0.88)
        add_stroke(
            tool="arrow" if branch else "line",
            color=accent,
            width=2.2,
            points=[
                CanvasPoint(x=0.08, y=line_y),
                CanvasPoint(x=0.76, y=line_y),
            ],
            duration_ms=400,
        )
        return strokes

    if payload.op == "append_text":
        body = text or caption or latex or "要点提示"
        add_stroke(
            tool="text",
            color=primary,
            width=2.2,
            box=CanvasBox(x=0.06, y=base_y, w=0.86, h=0.088),
            text=body,
            duration_ms=_clamp_duration(450 + min(520, len(body) * 16)),
        )
        underline_y = _clamp(base_y + 0.096, 0.08, 0.88)
        add_stroke(
            tool="line",
            color=accent,
            width=2.0,
            points=[
                CanvasPoint(x=0.06, y=underline_y),
                CanvasPoint(x=0.68, y=underline_y),
            ],
            duration_ms=380,
        )
        return strokes

    # draw_callout：按语义关键词匹配几何示意图，并附带清晰说明标签。
    combined = f"{caption} {text} {latex}".strip()
    if _AXES_HINT_RE.search(combined):
        add_stroke(
            tool="axes",
            color=primary,
            width=2.4,
            box=CanvasBox(x=0.08, y=base_y, w=0.34, h=0.135),
            duration_ms=760,
        )
        add_stroke(
            tool="pen",
            color=accent,
            width=2.6,
            points=_curve_points(0.08, base_y, 0.34, 0.135),
            duration_ms=640,
        )
    elif _CIRCLE_HINT_RE.search(combined):
        add_stroke(
            tool="circle",
            color=primary,
            width=2.4,
            box=CanvasBox(x=0.10, y=base_y, w=0.22, h=0.135),
            duration_ms=720,
        )
        mid_y = _clamp(base_y + 0.0675, 0.06, 0.88)
        add_stroke(
            tool="line",
            color=accent,
            width=2.0,
            points=[CanvasPoint(x=0.21, y=mid_y), CanvasPoint(x=0.32, y=mid_y)],
            duration_ms=380,
        )
    elif _ARROW_HINT_RE.search(combined):
        line_y = _clamp(base_y + 0.068, 0.06, 0.88)
        add_stroke(
            tool="arrow",
            color=primary,
            width=2.6,
            points=[CanvasPoint(x=0.08, y=line_y), CanvasPoint(x=0.40, y=line_y)],
            duration_ms=520,
        )
        add_stroke(
            tool="rect",
            color=accent,
            width=2.0,
            box=CanvasBox(x=0.16, y=_clamp(base_y + 0.025, 0.06, 0.82), w=0.14, h=0.086),
            duration_ms=460,
        )
    else:
        add_stroke(
            tool="rect",
            color=primary,
            width=2.4,
            box=CanvasBox(x=0.06, y=base_y, w=0.34, h=0.128),
            duration_ms=600,
        )
        arrow_y = _clamp(base_y + 0.064, 0.06, 0.88)
        add_stroke(
            tool="arrow",
            color=accent,
            width=2.2,
            points=[CanvasPoint(x=0.40, y=arrow_y), CanvasPoint(x=0.46, y=arrow_y)],
            duration_ms=400,
        )

    label_text = text or caption
    if latex and not label_text:
        add_stroke(
            tool="latex",
            color=primary,
            width=2.4,
            box=CanvasBox(x=0.47, y=_clamp(base_y + 0.015, 0.06, 0.80), w=0.46, h=0.095),
            latex=latex,
            duration_ms=_clamp_duration(620 + min(380, len(latex) * 10)),
        )
    else:
        final_label = label_text or "关键示意图"
        add_stroke(
            tool="text",
            color=primary,
            width=2.2,
            box=CanvasBox(x=0.47, y=_clamp(base_y + 0.018, 0.06, 0.80), w=0.46, h=0.096),
            text=final_label,
            duration_ms=_clamp_duration(450 + min(480, len(final_label) * 16)),
        )
    return strokes


def enrich_node_whiteboard_strokes(
    actions: list[TeachingAction],
    *,
    branch: bool = False,
) -> list[TeachingAction]:
    """为节点内缺失 strokes 的非清屏 whiteboard_draw 动作补充统一笔迹。"""
    enriched: list[TeachingAction] = []
    slot_index = 0
    for item in actions:
        root = item.root
        if isinstance(root, WhiteboardDrawAction):
            payload = root.payload
            if payload.op == "clear":
                slot_index = 0
                enriched.append(item)
                continue
            if not payload.strokes:
                strokes = payload_to_strokes(
                    payload,
                    source_type=root.source_type,
                    slot_index=slot_index,
                    branch=branch,
                )
                updated_payload = payload.model_copy(update={"strokes": strokes})
                updated_action = root.model_copy(update={"payload": updated_payload})
                enriched.append(TeachingAction(updated_action))
            else:
                enriched.append(item)
            slot_index += 1
        else:
            enriched.append(item)
    return enriched


def _stroke_center(stroke: CanvasStroke) -> tuple[float, float] | None:
    if stroke.points:
        avg_x = sum(pt.x for pt in stroke.points) / len(stroke.points)
        avg_y = sum(pt.y for pt in stroke.points) / len(stroke.points)
        return avg_x, avg_y
    if stroke.box is not None:
        return stroke.box.x + stroke.box.w / 2, stroke.box.y + stroke.box.h / 2
    return None


def summarize_student_strokes(strokes: list[CanvasStroke]) -> str:
    """将学生在画布上提交的笔迹集合摘要为支线答疑可读文本。"""
    if not strokes:
        return ""
    tools: list[str] = []
    notes: list[str] = []
    centers: list[tuple[float, float]] = []
    for stroke in strokes:
        label = _TOOL_LABELS.get(stroke.tool, stroke.tool)
        if label not in tools:
            tools.append(label)
        if stroke.text and stroke.text.strip():
            notes.append(stroke.text.strip()[:80])
        if stroke.latex and stroke.latex.strip():
            notes.append(stroke.latex.strip()[:80])
        center = _stroke_center(stroke)
        if center is not None:
            centers.append(center)

    region = ""
    if centers:
        cx = sum(pt[0] for pt in centers) / len(centers)
        cy = sum(pt[1] for pt in centers) / len(centers)
        horiz = "左侧" if cx < 0.35 else ("右侧" if cx > 0.65 else "中部")
        vert = "上方" if cy < 0.35 else ("下方" if cy > 0.65 else "中间")
        region = f"，位置大致在黑板{vert}{horiz}"

    parts = [f"学生在黑板绘制了 {len(strokes)} 笔（工具：{'、'.join(tools)}{region}）"]
    if notes:
        parts.append(f"标注内容：{'；'.join(notes[:4])}")
    return "；".join(parts)
