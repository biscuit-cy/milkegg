"""验证 Milestone C 的支线画板联动、语音打断端点与动作降级回填。"""

import io
import json
import wave
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.models import ConfusionMarker, LessonScriptNode
from app.providers.base import Speech, Transcript
from app.providers.gateway import PayloadTooLargeError
from app.providers.mock import MockASRProvider, MockLLMProvider, MockTTSProvider
from app.schemas.actions import TeachingAction
from app.services.teaching.actions import enrich

Classroom = tuple[TestClient, str]


def _make_wav_bytes(duration_ms: int = 200) -> bytes:
    """生成最小合法单声道 16kHz PCM WAV 字节流。"""
    buf = io.BytesIO()
    sample_rate = 16000
    frames = max(1, sample_rate * duration_ms // 1000)
    with wave.open(buf, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        wav.writeframes(b"\x00\x00" * frames)
    return buf.getvalue()


@pytest.fixture
def seeded_session(classroom: Classroom) -> tuple[TestClient, str, str, str]:
    """创建含传统无 strokes 白板动作的示例课程与授课会话。"""
    client, lesson_url = classroom
    lesson = client.get(lesson_url).json()
    lesson_id = lesson["id"]

    async def seed() -> None:
        async with client.app.state.session_factory() as db:
            for index, tag in enumerate(("无穷间断点", "换元上下限")):
                node_id = f"r6-node-{index}"
                actions = [
                    {
                        "action_id": f"{node_id}-0",
                        "node_id": node_id,
                        "sequence": 0,
                        "type": "speak",
                        "source_type": "teacher_original",
                        "teacher_audio_ref": {
                            "start_ms": index * 2000,
                            "end_ms": index * 2000 + 1800,
                        },
                        "payload": {"text": f"我们先来看{tag}这一步。"},
                    },
                    {
                        "action_id": f"{node_id}-1",
                        "node_id": node_id,
                        "sequence": 1,
                        "type": "whiteboard_draw",
                        "source_type": "ai_expansion",
                        "payload": {
                            "op": "append_latex",
                            "group_id": f"g_{index}",
                            "latex": r"\int_0^1 \frac{1}{\sqrt{x}}\,dx = 2",
                            "caption": f"{tag}关键公式",
                        },
                    },
                    {
                        "action_id": f"{node_id}-2",
                        "node_id": node_id,
                        "sequence": 2,
                        "type": "speak",
                        "source_type": "ai_expansion",
                        "payload": {"text": "注意把瑕点留给极限处理。"},
                    },
                ]
                db.add(
                    LessonScriptNode(
                        id=node_id,
                        lesson_id=lesson_id,
                        node_index=index,
                        title=tag,
                        concept_tags_json=[tag],
                        source_type="teacher_original",
                        teacher_audio_start_ms=index * 2000,
                        teacher_audio_end_ms=index * 2000 + 1800,
                        slide_page_index=index + 1,
                        actions_json=actions,
                    )
                )
            db.add(ConfusionMarker(lesson_id=lesson_id, timestamp_ms=500, note="瑕点极限易错"))
            await db.commit()

    assert client.portal is not None
    client.portal.call(seed)

    created = client.post(
        f"{lesson_url}/sessions",
        json={"mode": "continuous", "start_node_index": 0},
    )
    assert created.status_code == 201, created.text
    session_url = f"/api/v1/sessions/{created.json()['id']}"
    weak_points_url = f"/api/v1/courses/{lesson['course_id']}/weak-points"
    return client, lesson_url, session_url, weak_points_url


def test_actions_enrich_backfills_strokes_and_falls_back_on_tts_error(
    seeded_session: tuple[TestClient, str, str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证 enrich() 为旧白板动作回填 strokes，且 TTS 异常时优雅降级不返回 500。"""
    client, _, session_url, _ = seeded_session

    # 1) 直接验证 enrich() 行为：旧 whiteboard_draw 回填 strokes + clear 保持空 + TTS 失败降级
    class FailingTTS:
        async def synthesize(self, text: str, output_path: Path) -> Speech:
            output_path.write_bytes(b"partial-audio")
            raise RuntimeError("模拟网络超时")

    raw_actions = [
        TeachingAction.model_validate({
            "action_id": "a-wb-0",
            "node_id": "n-0",
            "sequence": 0,
            "type": "whiteboard_draw",
            "source_type": "teacher_original",
            "teacher_audio_ref": {"start_ms": 0, "end_ms": 1000},
            "payload": {"op": "append_text", "group_id": "g0", "text": "旧版无笔迹板书"},
        }),
        TeachingAction.model_validate({
            "action_id": "a-wb-clear",
            "node_id": "n-0",
            "sequence": 1,
            "type": "whiteboard_draw",
            "source_type": "ai_expansion",
            "payload": {"op": "clear", "group_id": "g0"},
        }),
        TeachingAction.model_validate({
            "action_id": "a-speak-0",
            "node_id": "n-0",
            "sequence": 2,
            "type": "speak",
            "source_type": "ai_expansion",
            "payload": {"text": "先确认无穷间断点位置，再取右极限。"},
        }),
    ]
    assert client.portal is not None
    enriched = client.portal.call(enrich, raw_actions, FailingTTS(), tmp_path)
    assert len(enriched[0].root.payload.strokes) >= 2
    assert enriched[0].root.payload.strokes[0].author == "ai_teacher"
    assert enriched[1].root.payload.strokes == []
    speak_payload = enriched[2].root.payload
    assert speak_payload.audio_url is None
    assert speak_payload.duration_ms > 0
    assert len(speak_payload.word_timings) >= 2
    assert list((tmp_path / "tts").glob("*.mp3")) == []

    # 2) 通过 /next 路由验证整条主线返回 HTTP 200 且包含回填后的 strokes 与降级字幕
    async def broken_tts(self: MockTTSProvider, text: str, output_path: Path) -> Speech:
        output_path.write_bytes(b"corrupt")
        raise OSError("TTS 网关暂不可达")

    monkeypatch.setattr(MockTTSProvider, "synthesize", broken_tts)
    resp = client.post(f"{session_url}/next")
    assert resp.status_code == 200, resp.text
    actions = resp.json()["actions"]
    wb = next(item for item in actions if item["type"] == "whiteboard_draw")
    assert len(wb["payload"]["strokes"]) >= 2
    assert all(
        s["author"] == "ai_teacher" and s["locked"] is True for s in wb["payload"]["strokes"]
    )
    first_speak = next(item for item in actions if item["type"] == "speak")
    assert first_speak["payload"]["audio_url"] is None
    assert first_speak["payload"]["duration_ms"] > 0
    assert first_speak["payload"]["word_timings"]


def test_branch_allow_board_draw_fences_plain_fallback_and_student_strokes(
    seeded_session: tuple[TestClient, str, str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证支线默认序列、allow_board_draw（含围栏 JSON 与纯文本降级）及学生笔迹透传。"""
    client, _, session_url, _ = seeded_session
    client.post(f"{session_url}/next").raise_for_status()

    # 默认 allow_board_draw=False 保持 ["branch_enter", "speak"]
    default_resp = client.post(
        f"{session_url}/interrupt",
        json={"question": "为什么这里要拆区间？", "current_slide_page": 1, "action_index": 1},
    )
    assert default_resp.status_code == 200, default_resp.text
    assert [a["type"] for a in default_resp.json()["actions"]] == ["branch_enter", "speak"]

    # allow_board_draw=True + Markdown 围栏 JSON + student_strokes 摘要注入
    captured_prompts: list[str] = []

    async def fenced_branch_llm(self: MockLLMProvider, prompt: str) -> str:
        captured_prompts.append(prompt)
        return (
            "```json\n"
            + json.dumps(
                {
                    "answer": "看你画的区间草图，零点处函数值趋于无穷，所以必须用右极限逼近。",
                    "whiteboard_draws": [
                        {
                            "op": "append_latex",
                            "group_id": "branch_lim",
                            "latex": (
                                r"\lim_{\varepsilon\to 0^+}\int_{\varepsilon}^1 "
                                r"\frac{1}{\sqrt{x}}\,dx = 2"
                            ),
                            "caption": "瑕点右极限书写方式",
                        },
                        {
                            "op": "invalid_op",
                            "group_id": "bad",
                        },
                    ],
                },
                ensure_ascii=False,
            )
            + "\n```"
        )

    monkeypatch.setattr(MockLLMProvider, "generate", fenced_branch_llm)
    student_strokes = [
        {
            "stroke_id": "stu-1",
            "author": "student",
            "tool": "pen",
            "color": "#f6b94c",
            "points": [{"x": 0.12, "y": 0.24}, {"x": 0.28, "y": 0.30}],
            "text": "零点处无定义",
        }
    ]
    rich_resp = client.post(
        f"{session_url}/interrupt",
        json={
            "question": "零点能直接代进原函数吗？",
            "whiteboard_context": "当前已有积分原式",
            "allow_board_draw": True,
            "student_strokes": student_strokes,
        },
    )
    assert rich_resp.status_code == 200, rich_resp.text
    rich_data = rich_resp.json()
    assert [a["type"] for a in rich_data["actions"]] == [
        "branch_enter",
        "speak",
        "whiteboard_draw",
    ]
    wb_strokes = rich_data["actions"][2]["payload"]["strokes"]
    assert len(wb_strokes) >= 2
    assert all(s["author"] == "ai_teacher" and s["locked"] is True for s in wb_strokes)
    assert any(s["color"] in {"#7cc4fa", "#a5d4ff"} for s in wb_strokes)

    prompt_json = json.loads(captured_prompts[-1].split("\n", 1)[1])
    assert "学生在黑板绘制了 1 笔" in prompt_json["student_board_summary"]
    assert "零点处无定义" in prompt_json["whiteboard_context"]
    assert "当前已有积分原式" in prompt_json["whiteboard_context"]

    # allow_board_draw=True 但模型返回纯文本时，应优雅降级为 ["branch_enter", "speak"]
    async def plain_branch_llm(self: MockLLMProvider, prompt: str) -> str:
        return "不能直接代入，因为被积函数在零点没有定义，需要先取极限。"

    monkeypatch.setattr(MockLLMProvider, "generate", plain_branch_llm)
    fallback_resp = client.post(
        f"{session_url}/interrupt",
        json={"question": "那直接代会发生什么？", "allow_board_draw": True},
    )
    assert fallback_resp.status_code == 200, fallback_resp.text
    assert [a["type"] for a in fallback_resp.json()["actions"]] == ["branch_enter", "speak"]
    assert "不能直接代入" in fallback_resp.json()["answer_text"]


def test_interrupt_voice_endpoint_errors_and_resume_snapshot(
    seeded_session: tuple[TestClient, str, str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证 /interrupt-voice 的多模态转写、异常状态码映射及 /resume 快照精确恢复。"""
    client, _, session_url, weak_points_url = seeded_session
    client.post(f"{session_url}/next").raise_for_status()
    wav_bytes = _make_wav_bytes()

    # 1) 不支持的音频后缀 -> 415
    bad_ext = client.post(
        f"{session_url}/interrupt-voice",
        files={"file": ("note.txt", b"not audio", "text/plain")},
    )
    assert bad_ext.status_code == 415

    # 2) 非法 student_strokes_json -> 422
    bad_json = client.post(
        f"{session_url}/interrupt-voice",
        files={"file": ("voice.wav", wav_bytes, "audio/wav")},
        data={"student_strokes_json": "{broken"},
    )
    assert bad_json.status_code == 422

    bad_schema = client.post(
        f"{session_url}/interrupt-voice",
        files={"file": ("voice.wav", wav_bytes, "audio/wav")},
        data={
            "student_strokes_json": json.dumps([
                {
                    "stroke_id": "s1",
                    "author": "student",
                    "tool": "pen",
                    "color": "#f6b94c",
                    "points": [{"x": 1.8, "y": 0.2}],
                }
            ])
        },
    )
    assert bad_schema.status_code == 422

    # 3) 空 ASR 转写 -> 422
    async def empty_asr(self: MockASRProvider, audio_path: Path) -> list[Transcript]:
        return [{"start_ms": 0, "end_ms": 500, "text": "   ", "confidence": 0.9}]

    monkeypatch.setattr(MockASRProvider, "transcribe", empty_asr)
    empty_resp = client.post(
        f"{session_url}/interrupt-voice",
        files={"file": ("voice.wav", wav_bytes, "audio/wav")},
    )
    assert empty_resp.status_code == 422

    # 4) ASR PayloadTooLargeError -> 413
    async def oversized_asr(self: MockASRProvider, audio_path: Path) -> list[Transcript]:
        raise PayloadTooLargeError("音频超过 20 MiB 限制")

    monkeypatch.setattr(MockASRProvider, "transcribe", oversized_asr)
    too_large_resp = client.post(
        f"{session_url}/interrupt-voice",
        files={"file": ("voice.wav", wav_bytes, "audio/wav")},
    )
    assert too_large_resp.status_code == 413

    # 5) ASR ValueError（格式不支持 -> 415，其余 -> 422）与 RuntimeError -> 502
    async def unsupported_asr(self: MockASRProvider, audio_path: Path) -> list[Transcript]:
        raise ValueError("仅支持 WAV/MP3 音频")

    monkeypatch.setattr(MockASRProvider, "transcribe", unsupported_asr)
    assert (
        client.post(
            f"{session_url}/interrupt-voice",
            files={"file": ("voice.wav", wav_bytes, "audio/wav")},
        ).status_code
        == 415
    )

    async def invalid_asr(self: MockASRProvider, audio_path: Path) -> list[Transcript]:
        raise ValueError("ASR 返回格式异常")

    monkeypatch.setattr(MockASRProvider, "transcribe", invalid_asr)
    assert (
        client.post(
            f"{session_url}/interrupt-voice",
            files={"file": ("voice.wav", wav_bytes, "audio/wav")},
        ).status_code
        == 422
    )

    async def failing_asr(self: MockASRProvider, audio_path: Path) -> list[Transcript]:
        raise RuntimeError("语音网关连接失败")

    monkeypatch.setattr(MockASRProvider, "transcribe", failing_asr)
    bad_gw_resp = client.post(
        f"{session_url}/interrupt-voice",
        files={"file": ("voice.wav", wav_bytes, "audio/wav")},
    )
    assert bad_gw_resp.status_code == 502

    # 6) 合法 WAV 上传 -> ASR 转写 -> 支线带板书答疑 + WeakPointRecord + /resume 恢复快照
    async def valid_asr(self: MockASRProvider, audio_path: Path) -> list[Transcript]:
        assert audio_path.is_file() and audio_path.suffix == ".wav"
        return [
            {"start_ms": 0, "end_ms": 1400, "text": "请问换元上下限", "confidence": 0.96},
            {"start_ms": 1400, "end_ms": 2600, "text": "为什么也要跟着换？", "confidence": 0.95},
        ]

    monkeypatch.setattr(MockASRProvider, "transcribe", valid_asr)
    strokes_payload = [
        {
            "stroke_id": "stu-v1",
            "author": "student",
            "tool": "arrow",
            "color": "#f6b94c",
            "points": [{"x": 0.1, "y": 0.4}, {"x": 0.35, "y": 0.4}],
            "text": "区间端点映射",
        }
    ]
    ok_resp = client.post(
        f"{session_url}/interrupt-voice",
        files={"file": ("question.wav", wav_bytes, "audio/wav")},
        data={
            "current_slide_page": "1",
            "action_index": "2",
            "whiteboard_context": "正在讲解反常积分例题",
            "allow_board_draw": "true",
            "student_strokes_json": json.dumps(strokes_payload, ensure_ascii=False),
        },
    )
    assert ok_resp.status_code == 200, ok_resp.text
    ok_data = ok_resp.json()
    assert ok_data["session"]["state"] == "in_branch_qa"
    assert [a["type"] for a in ok_data["actions"]] == [
        "branch_enter",
        "speak",
        "whiteboard_draw",
    ]
    assert len(ok_data["actions"][2]["payload"]["strokes"]) >= 2
    assert "请问换元上下限 为什么也要跟着换？" in ok_data["answer_text"]

    snapshot = ok_data["session"]["mainline_snapshot_json"]
    assert (snapshot["node_index"], snapshot["action_index"], snapshot["slide_page_index"]) == (
        0,
        2,
        1,
    )
    assert snapshot["whiteboard_context"] == "正在讲解反常积分例题"

    weak_points = client.get(weak_points_url).json()
    assert len(weak_points) == 1
    assert weak_points[0]["trigger_source"] == "barge_in_question"
    assert "请问换元上下限" in weak_points[0]["summary"]

    resumed = client.post(f"{session_url}/resume")
    assert resumed.status_code == 200, resumed.text
    resumed_data = resumed.json()
    assert resumed_data["session"]["state"] == "playing_mainline"
    assert resumed_data["session"]["mainline_snapshot_json"] is None
    assert resumed_data["session"]["current_node_index"] == 0
    assert resumed_data["session"]["current_action_index"] == 2
    assert [a["type"] for a in resumed_data["actions"]] == ["branch_resume", "ppt_focus"]
    assert resumed_data["actions"][1]["payload"]["page_index"] == 1
