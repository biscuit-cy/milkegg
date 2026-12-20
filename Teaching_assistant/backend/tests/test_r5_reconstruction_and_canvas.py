"""验证 Milestone B 的统一画布笔迹引擎与反逐字复述脚本重建。"""

import json

import pytest
from fastapi.testclient import TestClient

from app.providers.mock import MockLLMProvider
from app.providers.reconstruction_mock import mock_script
from app.schemas.actions import (
    CanvasBox,
    CanvasPoint,
    CanvasStroke,
    TeachingAction,
    WhiteboardDrawPayload,
)
from app.services.teaching.canvas import (
    enrich_node_whiteboard_strokes,
    payload_to_strokes,
    summarize_student_strokes,
)


def _assert_stroke_invariants(strokes: list[CanvasStroke], *, expected_primary: str) -> None:
    assert len(strokes) >= 2
    assert strokes[0].color in {expected_primary, "#a5d4ff", "#d9e2ec"}
    for stroke in strokes:
        assert stroke.author == "ai_teacher"
        assert stroke.locked is True
        assert 350 <= stroke.duration_ms <= 1100
        for pt in stroke.points:
            assert 0.0 <= pt.x <= 1.0
            assert 0.0 <= pt.y <= 1.0
        if stroke.box is not None:
            assert 0.0 <= stroke.box.x <= 1.0
            assert 0.0 <= stroke.box.y <= 1.0
            assert 0.0 < stroke.box.w <= 1.0
            assert 0.0 < stroke.box.h <= 1.0
            assert stroke.box.y + stroke.box.h <= 1.0


def test_canvas_payload_to_strokes_and_slots() -> None:
    """验证各白板操作转换为多笔迹序列、颜色区分、非重叠槽位与清屏行为。"""
    latex_payload = WhiteboardDrawPayload(
        op="append_latex",
        group_id="g_math",
        latex=r"\int_0^1 \frac{1}{\sqrt{x}}\,dx = 2",
        caption="先把瑕点放到积分下限再取极限",
    )
    teacher_strokes = payload_to_strokes(
        latex_payload, source_type="teacher_original", slot_index=0
    )
    _assert_stroke_invariants(teacher_strokes, expected_primary="#f4f6f0")
    assert [s.tool for s in teacher_strokes] == ["text", "latex", "line"]
    assert teacher_strokes[0].color == "#d9e2ec"
    assert teacher_strokes[1].color == "#f4f6f0"

    branch_strokes = payload_to_strokes(
        latex_payload, source_type="ai_expansion", slot_index=1, branch=True
    )
    _assert_stroke_invariants(branch_strokes, expected_primary="#7cc4fa")
    assert [s.tool for s in branch_strokes] == ["text", "latex", "arrow"]
    assert branch_strokes[1].color == "#7cc4fa"

    # 槽位 0..4 在垂直方向不重叠且保持在 [0.06, 0.88]
    slot_boxes_y = []
    for slot in range(5):
        st = payload_to_strokes(
            WhiteboardDrawPayload(op="append_text", group_id="g_txt", text=f"要点 {slot}"),
            source_type="ai_expansion",
            slot_index=slot,
        )
        assert [s.tool for s in st] == ["text", "line"]
        box = st[0].box
        assert box is not None
        assert 0.06 <= box.y
        assert st[1].points[0].y <= 0.88
        slot_boxes_y.append((box.y, st[1].points[0].y))
    for prev, curr in zip(slot_boxes_y, slot_boxes_y[1:], strict=False):
        assert curr[0] > prev[1]

    # draw_callout 按语义生成几何图形 + 标签
    axes_strokes = payload_to_strokes(
        WhiteboardDrawPayload(op="draw_callout", group_id="g_axes", caption="反常积分函数图像趋势"),
        source_type="ai_expansion",
    )
    assert [s.tool for s in axes_strokes] == ["axes", "pen", "text"]

    circle_strokes = payload_to_strokes(
        WhiteboardDrawPayload(op="draw_callout", group_id="g_circle", caption="单位圆第一象限"),
        source_type="teacher_original",
    )
    assert [s.tool for s in circle_strokes] == ["circle", "line", "text"]

    arrow_strokes = payload_to_strokes(
        WhiteboardDrawPayload(op="draw_callout", group_id="g_ptr", text="指针步长与区间移动"),
        source_type="ai_expansion",
    )
    assert [s.tool for s in arrow_strokes] == ["arrow", "rect", "text"]

    clear_strokes = payload_to_strokes(
        WhiteboardDrawPayload(op="clear", group_id="g_clear"),
        source_type="ai_expansion",
    )
    assert clear_strokes == []


def test_enrich_node_whiteboard_strokes_and_student_summary() -> None:
    """验证节点动作笔迹补齐（含 clear 重置槽位）及学生笔迹摘要生成。"""
    node_id = "node-wb"
    raw_actions = [
        TeachingAction.model_validate({
            "action_id": "a0",
            "node_id": node_id,
            "sequence": 0,
            "type": "whiteboard_draw",
            "source_type": "ai_expansion",
            "payload": {"op": "append_text", "group_id": "g1", "text": "第一步"},
        }),
        TeachingAction.model_validate({
            "action_id": "a1",
            "node_id": node_id,
            "sequence": 1,
            "type": "whiteboard_draw",
            "source_type": "ai_expansion",
            "payload": {"op": "clear", "group_id": "g1"},
        }),
        TeachingAction.model_validate({
            "action_id": "a2",
            "node_id": node_id,
            "sequence": 2,
            "type": "whiteboard_draw",
            "source_type": "ai_expansion",
            "payload": {"op": "append_text", "group_id": "g2", "text": "清屏后第一步"},
        }),
    ]
    enriched = enrich_node_whiteboard_strokes(raw_actions)
    s0 = enriched[0].root.payload.strokes
    s1 = enriched[1].root.payload.strokes
    s2 = enriched[2].root.payload.strokes
    assert len(s0) == 2
    assert s1 == []
    assert len(s2) == 2
    # clear 重置槽位后，y 回到第一个槽位
    assert s2[0].box is not None and s0[0].box is not None
    assert s2[0].box.y == s0[0].box.y

    assert summarize_student_strokes([]) == ""
    summary = summarize_student_strokes([
        CanvasStroke(
            stroke_id="stu_1",
            author="student",
            tool="pen",
            color="#f6b94c",
            points=[CanvasPoint(x=0.1, y=0.2), CanvasPoint(x=0.2, y=0.25)],
        ),
        CanvasStroke(
            stroke_id="stu_2",
            author="student",
            tool="rect",
            color="#f6b94c",
            box=CanvasBox(x=0.15, y=0.15, w=0.2, h=0.1),
            text="这里端点能直接代吗",
        ),
    ])
    assert "2 笔" in summary
    assert "自由画笔" in summary and "矩形框" in summary
    assert "这里端点能直接代吗" in summary


def test_mock_provider_outline_and_branch_board_draw() -> None:
    """验证 MockLLMProvider 支持教案大纲、带板书的支线 JSON 及反逐字转写。"""
    import asyncio

    llm = MockLLMProvider()
    outline_raw = asyncio.run(
        llm.generate(
            "LESSON_OUTLINE_V1\n"
            + json.dumps({
                "windows": [
                    {"window_index": 0, "slide_summary": "反常积分定义"},
                    {"window_index": 1, "slide_summary": "瑕点拆分与极限"},
                ]
            })
        )
    )
    outline = json.loads(outline_raw)
    assert "teacher_persona" in outline
    assert len(outline["window_plans"]) == 2

    branch_plain = asyncio.run(
        llm.generate(
            "BRANCH_QA_V1\n"
            + json.dumps({"question": "为什么要换上下限？", "concept": "换元", "teacher_text": []})
        )
    )
    assert "换元" in branch_plain
    assert not branch_plain.startswith("{")

    branch_rich = asyncio.run(
        llm.generate(
            "BRANCH_QA_V1\n"
            + json.dumps({
                "question": "为什么要换上下限？",
                "concept": "换元",
                "teacher_text": [],
                "allow_board_draw": True,
                "student_board_summary": "学生在黑板绘制了 1 笔",
            })
        )
    )
    parsed_branch = json.loads(branch_rich)
    assert "answer" in parsed_branch and len(parsed_branch["whiteboard_draws"]) == 1

    # mock_script 对长口语转写不得逐字照搬 >= 25 字连续片段
    stutter_asr = "那么，在区间上无界的函数的话，就是在某一点无界啊。那其他地方都好的，先算好再说。"
    draft = json.loads(
        mock_script(
            "RECONSTRUCT_LESSON_V1\n"
            + json.dumps({
                "lesson_title": "高等数学示例课",
                "subject_type": "math",
                "window": {
                    "start_ms": 0,
                    "end_ms": 5000,
                    "slide": {"page_index": 1, "text": "无界函数的反常积分", "image_url": "/x.png"},
                    "board": [],
                    "transcript": [{"start_ms": 0, "end_ms": 5000, "text": stutter_asr}],
                    "markers": [],
                },
            })
        )
    )
    spoken = draft["nodes"][0]["actions"][0]["payload"]["text"]
    assert stutter_asr[:25] not in spoken


def _create_math_lesson(client: TestClient) -> str:
    course = client.post(
        "/api/v1/courses",
        json={"title": "高等数学示例课", "subject_type": "math"},
    ).json()
    lesson = client.post(
        f"/api/v1/courses/{course['id']}/lessons",
        json={"title": "示例课堂"},
    ).json()
    return f"/api/v1/lessons/{lesson['id']}"


def test_multi_window_outline_and_fence_fallback(
    classroom: tuple[TestClient, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """多窗口触发 LESSON_OUTLINE_V1（含围栏剥离与非 JSON 降级），且单窗口保持不触发。"""
    client, _ = classroom
    lesson_url = _create_math_lesson(client)
    client.post(
        f"{lesson_url}/upload/audio",
        json={
            "segments": [
                {"start_ms": 0, "end_ms": 2000, "text": "第一段极限引入推导"},
                {"start_ms": 3000, "end_ms": 5000, "text": "第二段反常积分拆解"},
            ]
        },
    ).raise_for_status()
    # 通过手工对齐建立两个独立窗口
    client.post(f"{lesson_url}/align").raise_for_status()
    # 人工确保存在两条独立窗口
    lesson_id = client.get(lesson_url).json()["id"]

    async def seed_two_links() -> None:
        from sqlalchemy import delete

        from app.models import AlignmentLink

        async with client.app.state.session_factory() as db:
            await db.execute(delete(AlignmentLink).where(AlignmentLink.lesson_id == lesson_id))
            db.add_all([
                AlignmentLink(
                    lesson_id=lesson_id,
                    start_ms=0,
                    end_ms=2000,
                    slide_page_index=None,
                    board_photo_ids_json=[],
                    confidence=0.9,
                    method="keyword_match",
                ),
                AlignmentLink(
                    lesson_id=lesson_id,
                    start_ms=3000,
                    end_ms=5000,
                    slide_page_index=None,
                    board_photo_ids_json=[],
                    confidence=0.9,
                    method="keyword_match",
                ),
            ])
            await db.commit()

    assert client.portal is not None
    client.portal.call(seed_two_links)

    outline_prompts: list[str] = []
    reconstruct_prompts: list[str] = []

    async def fenced_generate(self: MockLLMProvider, prompt: str) -> str:
        if prompt.startswith("LESSON_OUTLINE_V1\n"):
            outline_prompts.append(prompt)
            payload = {
                "teacher_persona": {"lecture_style": "逐层推进，先明确瑕点位置"},
                "window_plans": [
                    {"window_index": 0, "focus": "极限定义回顾", "bridge_to_next": "引出瑕点"},
                    {
                        "window_index": 1,
                        "focus": "反常积分收敛性",
                        "transition_from_prev": "承接极限",
                    },
                ],
            }
            return "```json\n" + json.dumps(payload, ensure_ascii=False) + "\n```"
        reconstruct_prompts.append(prompt)
        return mock_script(prompt)

    monkeypatch.setattr(MockLLMProvider, "generate", fenced_generate)
    resp = client.post(f"{lesson_url}/reconstruct")
    assert resp.status_code == 200, resp.text
    assert len(outline_prompts) == 1
    assert len(reconstruct_prompts) == 2
    assert all("window_plan" in p and "teacher_persona" in p for p in reconstruct_prompts)

    # 验证所有非清屏 whiteboard_draw 动作都已生成统一画布笔迹 strokes
    nodes = resp.json()
    wb_actions = [
        act
        for node in nodes
        for act in node["actions_json"]
        if act["type"] == "whiteboard_draw" and act["payload"]["op"] != "clear"
    ]
    assert len(wb_actions) >= 2
    for wb in wb_actions:
        assert len(wb["payload"]["strokes"]) >= 2
        assert all(
            s["author"] == "ai_teacher" and s["locked"] is True for s in wb["payload"]["strokes"]
        )

    # 当 LESSON_OUTLINE_V1 返回非 JSON 时仍应优雅降级成功
    async def broken_outline_generate(self: MockLLMProvider, prompt: str) -> str:
        if prompt.startswith("LESSON_OUTLINE_V1\n"):
            return "这不是有效的 JSON"
        return mock_script(prompt)

    monkeypatch.setattr(MockLLMProvider, "generate", broken_outline_generate)
    fallback_resp = client.post(f"{lesson_url}/reconstruct")
    assert fallback_resp.status_code == 200, fallback_resp.text


def test_anti_verbatim_guard_and_retry_accounting(
    classroom: tuple[TestClient, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证反逐字复述守卫触发重写、不误标 verified 为 corrected，且最终软降级不崩溃。"""
    client, _ = classroom
    lesson_url = _create_math_lesson(client)
    raw_stutter = (
        "那么，在区间上无界的函数的话，就是在某一点无界啊。那其他地方都好的，我们先算好再说。"
    )
    client.post(
        f"{lesson_url}/upload/audio",
        json={"segments": [{"start_ms": 0, "end_ms": 4000, "text": raw_stutter}]},
    ).raise_for_status()
    client.post(f"{lesson_url}/align").raise_for_status()

    calls: list[str] = []

    async def rewrite_on_second_try(self: MockLLMProvider, prompt: str) -> str:
        calls.append(prompt)
        draft = json.loads(mock_script(prompt))
        if len(calls) == 1:
            # 第一次故意照搬原始口语转写，同时给出正确 math_checks
            draft["nodes"][0]["actions"][0]["payload"]["text"] = raw_stutter
        else:
            # 第二次改写为流畅助教口语，保留正确 math_checks
            draft["nodes"][0]["actions"][0]["payload"]["text"] = (
                "老师在这里先提醒大家：函数只在区间端点附近无界，其余位置都连续，所以先把瑕点拆出来处理。"
            )
        return json.dumps(draft, ensure_ascii=False)

    monkeypatch.setattr(MockLLMProvider, "generate", rewrite_on_second_try)
    resp = client.post(f"{lesson_url}/reconstruct")
    assert resp.status_code == 200, resp.text
    assert len(calls) == 2
    assert "禁止照抄老师口语转写" in calls[1]
    assert "检测到以下照搬片段" in calls[1]

    original, expansion = resp.json()
    assert original["source_type"] == "teacher_original"
    assert original["actions_json"][0]["teacher_audio_ref"] == {"start_ms": 0, "end_ms": 4000}
    spoken_orig = original["actions_json"][0]["payload"]["text"]
    assert "在区间上无界的函数的话就是在某一点无界" not in spoken_orig

    # 仅因风格重写重试且验算始终通过时，verify_badge 仍为 verified 而非 corrected！
    badges = [a for a in expansion["actions_json"] if a["type"] == "verify_badge"]
    assert badges and badges[0]["payload"]["status"] == "verified"

    # 若多次仍触发软重叠守卫且结构合法，应回退 last_valid 而不报错 500
    async def stubborn_verbatim(self: MockLLMProvider, prompt: str) -> str:
        draft = json.loads(mock_script(prompt))
        draft["nodes"][0]["actions"][0]["payload"]["text"] = raw_stutter
        return json.dumps(draft, ensure_ascii=False)

    monkeypatch.setattr(MockLLMProvider, "generate", stubborn_verbatim)
    soft_resp = client.post(f"{lesson_url}/reconstruct")
    assert soft_resp.status_code == 200, soft_resp.text


def test_anti_verbatim_multi_retry_does_not_early_return_and_preserves_verified(
    classroom: tuple[TestClient, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """前两次均照搬时不得提前放行，第三次改写合格后应返回干净版本且维持 verified。"""
    client, _ = classroom
    lesson_url = _create_math_lesson(client)
    raw_stutter = (
        "那其他地方都好的，啊，那么我们只允许区间上只有一个啊无穷间断点，先先算好再说。先算好再说。明白没有？"
    )
    client.post(
        f"{lesson_url}/upload/audio",
        json={"segments": [{"start_ms": 0, "end_ms": 5000, "text": raw_stutter}]},
    ).raise_for_status()
    client.post(f"{lesson_url}/align").raise_for_status()

    calls: list[str] = []

    async def rewrite_on_third_try(self: MockLLMProvider, prompt: str) -> str:
        calls.append(prompt)
        draft = json.loads(mock_script(prompt))
        if len(calls) <= 2:
            draft["nodes"][0]["actions"][0]["payload"]["text"] = raw_stutter
        else:
            draft["nodes"][0]["actions"][0]["payload"]["text"] = (
                "老师在这里先界定讨论范围：区间内仅允许存在一个无穷间断点，其余部分保持连续。"
            )
        return json.dumps(draft, ensure_ascii=False)

    monkeypatch.setattr(MockLLMProvider, "generate", rewrite_on_third_try)
    resp = client.post(f"{lesson_url}/reconstruct")
    assert resp.status_code == 200, resp.text
    assert len(calls) == 3
    assert "禁止照抄老师口语转写" in calls[1]
    assert "禁止照抄老师口语转写" in calls[2]

    original, expansion = resp.json()
    spoken = original["actions_json"][0]["payload"]["text"]
    assert "明白没有" not in spoken and "先先算好" not in spoken
    badges = [a for a in expansion["actions_json"] if a["type"] == "verify_badge"]
    assert badges and badges[0]["payload"]["status"] == "verified"


def test_anti_verbatim_catches_ai_expansion_echo_and_short_asr_segment(
    classroom: tuple[TestClient, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ai_expansion 复读转写与短句转写照搬均应被拦截并附带片段提示触发改写。"""
    client, _ = classroom
    lesson_url = _create_math_lesson(client)
    short_closing = "好，这个问题的话我们再讲。"
    client.post(
        f"{lesson_url}/upload/audio",
        json={"segments": [{"start_ms": 0, "end_ms": 2500, "text": short_closing}]},
    ).raise_for_status()
    client.post(f"{lesson_url}/align").raise_for_status()

    calls: list[str] = []

    async def echo_in_short_and_expansion(self: MockLLMProvider, prompt: str) -> str:
        calls.append(prompt)
        draft = json.loads(mock_script(prompt))
        if len(calls) == 1:
            # 第一次在 ai_expansion 中照搬短转写尾句
            draft["nodes"][0]["actions"][0]["payload"]["text"] = (
                "这一步我们先完成条件确认，准备进入下一题。"
            )
            draft["nodes"][1]["actions"][0]["payload"]["text"] = (
                f"顺着刚才的提示，{short_closing}"
            )
        else:
            draft["nodes"][0]["actions"][0]["payload"]["text"] = (
                "这一步我们先完成条件确认，准备进入下一题。"
            )
            draft["nodes"][1]["actions"][0]["payload"]["text"] = (
                "接下来，我们把目光转到下一个典型问题上，看看拆分条件怎么应用。"
            )
        return json.dumps(draft, ensure_ascii=False)

    monkeypatch.setattr(MockLLMProvider, "generate", echo_in_short_and_expansion)
    resp = client.post(f"{lesson_url}/reconstruct")
    assert resp.status_code == 200, resp.text
    assert len(calls) == 2
    assert short_closing in calls[1]
    _, expansion = resp.json()
    assert short_closing not in expansion["actions_json"][0]["payload"]["text"]


def test_style_sample_cap_sympy_whitelist_prompt_and_best_last_valid(
    classroom: tuple[TestClient, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证风格样本上限<=3、白名单提示、非法变量重试提示及更优 last_valid 保留。"""
    client, _ = classroom
    lesson_url = _create_math_lesson(client)
    segments = [
        {"start_ms": i * 1000, "end_ms": (i + 1) * 1000, "text": f"分段文本{i}"}
        for i in range(10)
    ]
    client.post(f"{lesson_url}/upload/audio", json={"segments": segments}).raise_for_status()
    client.post(f"{lesson_url}/align").raise_for_status()

    calls: list[str] = []

    async def invalid_var_then_worse_then_keep_best(self: MockLLMProvider, prompt: str) -> str:
        calls.append(prompt)
        draft = json.loads(mock_script(prompt))
        if len(calls) == 1:
            # 1 个非法符号 p -> 1 条 warning
            draft["nodes"][1]["math_checks"] = [{
                "operation": "integral",
                "expression": "x*exp(-p*x)",
                "lower": "0",
                "upper": "oo",
                "expected": "1/p**2",
            }]
        elif len(calls) == 2:
            # 改写为合法正参数 2 并通过验算
            draft["nodes"][1]["math_checks"] = [{
                "operation": "integral",
                "expression": "x*exp(-2*x)",
                "lower": "0",
                "upper": "oo",
                "expected": "1/4",
            }]
        return json.dumps(draft, ensure_ascii=False)

    monkeypatch.setattr(MockLLMProvider, "generate", invalid_var_then_worse_then_keep_best)
    resp = client.post(f"{lesson_url}/reconstruct")
    assert resp.status_code == 200, resp.text
    assert len(calls) == 2

    payload = json.loads(calls[0].split("\n", 1)[1])
    assert len(payload["teacher_style_samples"]) <= 3
    assert "仅参考老师口吻风格，严禁剧透或复述其他窗口的知识点" in payload["instructions"]
    assert "x, t, u, y, n, a, b" in payload["instructions"]
    assert "不要使用 p、k" in payload["instructions"]

    assert "SymPy 验算器仅允许变量 x, t, u, y, n, a, b" in calls[1]
    _, expansion = resp.json()
    badges = [a for a in expansion["actions_json"] if a["type"] == "verify_badge"]
    assert badges and badges[0]["payload"]["status"] == "corrected"

    # 若后续尝试产生更多失败（2 warnings > 1 warning），最终 last_valid 应保留失败更少的候选
    calls.clear()

    async def keep_fewer_failures(self: MockLLMProvider, prompt: str) -> str:
        calls.append(prompt)
        draft = json.loads(mock_script(prompt))
        bad_check = {
            "operation": "integral",
            "expression": "x*exp(-p*x)",
            "lower": "0",
            "upper": "oo",
            "expected": "1/p**2",
        }
        if len(calls) == 1:
            draft["nodes"][1]["math_checks"] = [bad_check]
        else:
            draft["nodes"][1]["math_checks"] = [bad_check, {**bad_check, "expected": "1/k**2"}]
        return json.dumps(draft, ensure_ascii=False)

    monkeypatch.setattr(MockLLMProvider, "generate", keep_fewer_failures)
    resp_best = client.post(f"{lesson_url}/reconstruct")
    assert resp_best.status_code == 200, resp_best.text
    _, exp_best = resp_best.json()
    assert len(exp_best["verification_json"]["checks"]) == 1
