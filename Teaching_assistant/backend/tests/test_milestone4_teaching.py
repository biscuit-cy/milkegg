"""验证授课动作、支线快照和课程薄弱点的完整交互。"""

import json

import pytest
from fastapi.testclient import TestClient

from app.models import ConfusionMarker, LessonScriptNode

Classroom = tuple[TestClient, str]


@pytest.fixture
def teaching(classroom: Classroom) -> tuple[TestClient, str, str]:
    """创建两个连续节点和一个已对齐的不懂打点。"""
    client, lesson_url = classroom
    lesson = client.get(lesson_url).json()
    lesson_id = lesson["id"]
    assert client.post(f"{lesson_url}/sessions", json={"mode": "continuous"}).status_code == 409

    async def seed() -> None:
        async with client.app.state.session_factory() as db:
            for index, tag in enumerate(("积分定义", "换元上下限")):
                node_id = f"node-{index}"
                actions = [
                    {
                        "action_id": f"{node_id}-{offset}",
                        "node_id": node_id,
                        "sequence": offset,
                        "type": kind,
                        "source_type": "teacher_original",
                        "teacher_audio_ref": {
                            "start_ms": index * 1000,
                            "end_ms": index * 1000 + 900,
                        },
                        "payload": payload,
                    }
                    for offset, (kind, payload) in enumerate(
                        [
                            ("speak", {"text": f"请看{tag}。"}),
                            ("speak", {"text": "现在代入端点。"}),
                            (
                                "checkpoint_pause",
                                {
                                    "prompt": "新变量的上限是什么？",
                                    "expected_concepts": ["pi/6"],
                                    "hint": "想一想正弦值等于二分之一的角。",
                                },
                            ),
                        ]
                    )
                ]
                db.add(
                    LessonScriptNode(
                        id=node_id,
                        lesson_id=lesson_id,
                        node_index=index,
                        title=tag,
                        concept_tags_json=[tag],
                        source_type="teacher_original",
                        teacher_audio_start_ms=index * 1000,
                        teacher_audio_end_ms=index * 1000 + 900,
                        slide_page_index=index + 1,
                        actions_json=actions,
                    )
                )
            db.add(ConfusionMarker(lesson_id=lesson_id, timestamp_ms=1500, note="忘记同步换端点"))
            await db.commit()

    assert client.portal is not None
    client.portal.call(seed)
    return client, lesson_url, f"/api/v1/courses/{lesson['course_id']}/weak-points"


def open_session(client: TestClient, lesson: str, start: int = 0) -> str:
    """通过公开接口开课并返回会话地址。"""
    response = client.post(
        f"{lesson}/sessions",
        json={"mode": "continuous", "start_node_index": start},
    )
    assert response.status_code == 201, response.text
    return f"/api/v1/sessions/{response.json()['id']}"


def test_next_and_stream(teaching: tuple[TestClient, str, str]) -> None:
    """主线语音补齐时间并通过标准 SSE 信封输出。"""
    client, lesson, _ = teaching
    session = open_session(client, lesson)
    result = client.post(f"{session}/next").json()
    assert result["node"]["node_index"] == 0
    assert result["session"]["current_node_index"] == 1
    assert [item["type"] for item in result["actions"]] == ["speak", "speak"]
    audio = result["actions"][0]["payload"]
    assert "audio_url" in audio and audio["duration_ms"] > 0 and audio["word_timings"]

    response = client.get(f"{session}/stream")
    assert response.headers["content-type"].startswith("text/event-stream")
    events = [
        (kind.removeprefix("event: "), json.loads(data.removeprefix("data: ")))
        for kind, data in (part.splitlines() for part in response.text.strip().split("\n\n"))
    ]
    assert [kind for kind, _ in events] == ["action", "action", "done"]
    assert events[0][1]["node_id"] == "node-1"
    assert events[-1][1] == {
        "session_id": session.rsplit("/", 1)[-1],
        "state": "playing_mainline",
    }
    assert client.get(session).json()["current_node_index"] == 1
    assert client.post(f"{session}/next").json()["session"]["state"] == "completed"
    final = client.post(f"{session}/next").json()
    assert final["node"] is None and final["actions"] == []


def test_interrupt_and_resume(teaching: tuple[TestClient, str, str]) -> None:
    """首次打断保存第二节点的现场，追问合并计数并精确续播。"""
    client, lesson, points = teaching
    session = open_session(client, lesson)
    open_session(client, lesson)
    assert client.get(points).json()[0]["encounter_count"] == 1
    assert client.post(f"{session}/resume").status_code == 409
    client.post(f"{session}/next").raise_for_status()
    first = client.post(
        f"{session}/interrupt",
        json={
            "question": "为什么要换上下限？",
            "action_index": 1,
            "current_slide_page": 2,
            "whiteboard_context": "代入端点",
            "code_context": "示例代码",
        },
    ).json()
    snapshot = first["session"]["mainline_snapshot_json"]
    assert (snapshot["node_index"], snapshot["action_index"], snapshot["slide_page_index"]) == (
        1,
        1,
        2,
    )
    assert snapshot["whiteboard_context"] == "代入端点"
    assert snapshot["code_context"] == "示例代码"
    assert first["session"]["state"] == "in_branch_qa"
    assert [item["type"] for item in first["actions"]] == ["branch_enter", "speak"]
    assert client.get(session).json()["mainline_snapshot_json"] == snapshot
    second = client.post(
        f"{session}/interrupt",
        json={
            "question": "两个端点都要换吗？",
            "action_index": 0,
            "current_slide_page": 1,
        },
    ).json()
    assert second["session"]["mainline_snapshot_json"] == snapshot
    assert [item["role"] for item in second["session"]["branch_history_json"]] == [
        "student",
        "tutor",
        "student",
        "tutor",
    ]
    saved = client.get(points).json()
    assert len(saved) == 1 and saved[0]["encounter_count"] == 3
    assert saved[0]["id"] == first["weak_point"]["id"] == second["weak_point"]["id"]
    assert saved[0]["summary"] == "两个端点都要换吗？"
    resumed = client.post(f"{session}/resume").json()
    assert resumed["session"]["current_node_index"] == 1
    assert resumed["session"]["current_action_index"] == 1
    assert resumed["session"]["state"] == "playing_mainline"
    assert resumed["session"]["mainline_snapshot_json"] is None
    assert [item["type"] for item in resumed["actions"]] == ["branch_resume", "ppt_focus"]
    assert resumed["actions"][1]["payload"]["page_index"] == 2
    assert [item["sequence"] for item in client.post(f"{session}/next").json()["actions"]] == [1]


def test_guided_and_update_mastery(teaching: tuple[TestClient, str, str]) -> None:
    """切换引导模式，错答留在原检查点，对答解锁后续节点。"""
    client, lesson, points = teaching
    session = open_session(client, lesson)
    assert client.patch(f"{session}/mode", json={"mode": "guided"}).json()["mode"] == "guided"
    pause = client.post(f"{session}/next").json()
    assert pause["actions"][-1]["type"] == "checkpoint_pause"
    assert pause["session"]["state"] == "waiting_student_input"
    wrong = client.post(f"{session}/respond", json={"answer": "pi/4"}).json()
    assert wrong["correct"] is False
    assert wrong["session"]["state"] == "waiting_student_input"
    assert wrong["actions"][0]["type"] == "speak"
    point = client.get(points).json()[0]
    assert point["trigger_source"] == "guided_mistake" and point["mastery_level"] == 0.3
    right = client.post(f"{session}/respond", json={"answer": "pi/6"}).json()
    assert right["correct"] is True and right["session"]["state"] == "playing_mainline"
    assert right["session"]["current_node_index"] == 1
    target = f"/api/v1/weak-points/{point['id']}"
    assert client.patch(target, json={"mastery_level": 1.1}).status_code == 422
    assert client.patch(target, json={"resolved": True}).json()["mastery_level"] == 0.95
    assert (
        client.patch(
            target,
            json={
                "mastery_level": 0.7,
                "resolved": True,
            },
        ).json()["mastery_level"]
        == 0.7
    )
    assert client.get(points).json()[0]["mastery_level"] == 0.7


def test_interrupt_displayed_node_after_next(teaching: tuple[TestClient, str, str]) -> None:
    """浏览器仍在播放已下发节点时，以实际播放的节点保存快照。"""
    client, lesson, _ = teaching
    session = open_session(client, lesson)
    next_result = client.post(f"{session}/next").json()
    assert next_result["session"]["current_node_index"] == 1
    branch_result = client.post(
        f"{session}/interrupt",
        json={
            "question": "这里为什么要代入？",
            "current_slide_page": 1,
            "action_index": 1,
        },
    ).json()
    assert branch_result["session"]["mainline_snapshot_json"]["node_index"] == 0
    resumed = client.post(f"{session}/resume").json()
    assert resumed["session"]["current_action_index"] == 1
    assert client.post(f"{session}/next").json()["actions"][0]["action_id"] == "node-0-1"


def test_switch_mode_after_current_node_removed(teaching: tuple[TestClient, str, str]) -> None:
    """脚本重建导致当前节点消失时，切换模式仍应解除待作答状态而不是报错。"""
    client, lesson, _ = teaching
    session = open_session(client, lesson)
    assert client.patch(f"{session}/mode", json={"mode": "guided"}).status_code == 200
    paused = client.post(f"{session}/next").json()
    assert paused["session"]["state"] == "waiting_student_input"

    async def remove_current_node() -> None:
        async with client.app.state.session_factory() as db:
            node = await db.get(LessonScriptNode, "node-0")
            assert node is not None
            await db.delete(node)
            await db.commit()

    assert client.portal is not None
    client.portal.call(remove_current_node)
    switched = client.patch(f"{session}/mode", json={"mode": "continuous"})
    assert switched.status_code == 200, switched.text
    assert switched.json()["mode"] == "continuous"
    assert switched.json()["state"] == "playing_mainline"
    assert client.post(f"{session}/next").json()["session"]["state"] == "completed"
