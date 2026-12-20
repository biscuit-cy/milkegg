"""验证真实适配器配置及双学科导入和授课闭环。"""

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app
from app.providers import get_providers
from app.providers.edge_tts_provider import EdgeTTSProvider
from app.providers.real import (
    OpenAICompatASRProvider,
    OpenAICompatLLMProvider,
    OpenAICompatOmniProvider,
    OpenAICompatVLMProvider,
)
from scripts.seed_demo import DEMOS, seed_demo


@pytest.mark.parametrize("capability", ["llm", "vlm", "asr", "omni"])
def test_missing_key(capability: str) -> None:
    """真实适配器缺少密钥时报告对应环境变量。"""
    settings = Settings(_env_file=None, **{
        f"{capability}_provider": "openai_compat",
        f"{capability}_api_key": "",
    })
    with pytest.raises(ValueError, match=f"{capability.upper()}_API_KEY"):
        get_providers(settings)


async def test_real_providers() -> None:
    """验证工厂配置切换，构造期间无需访问网络。"""
    config = {
        f"{capability}_{name}": value
        for capability in ("llm", "vlm", "asr", "omni")
        for name, value in {
            "provider": "openai_compat", "base_url": "https://example.invalid/v1",
            "api_key": "test-token", "model": "test-model",
        }.items()
    }
    settings = Settings(
        _env_file=None, pipeline_mode="layered", tts_provider="edge_tts",
        tts_voice="zh-CN-YunxiNeural", **config,
    )
    providers = get_providers(settings)
    try:
        assert isinstance(providers.llm, OpenAICompatLLMProvider)
        assert isinstance(providers.vlm, OpenAICompatVLMProvider)
        assert isinstance(providers.asr, OpenAICompatASRProvider)
        assert isinstance(providers.omni, OpenAICompatOmniProvider)
        assert isinstance(providers.tts, EdgeTTSProvider)
        assert providers.tts.voice == settings.tts_voice
    finally:
        await providers.close()
    omni = get_providers(settings.model_copy(update={"pipeline_mode": "omni"}))
    try:
        assert omni.llm is omni.vlm is omni.omni
    finally:
        await omni.close()


@pytest.mark.parametrize("demo_index", [0, 1])
def test_seed_and_http_playback(
    tmp_path: Path, demo_index: int, c_runner_state: str,
) -> None:
    """通过 HTTP 检查真实验算结果，并验证第二节点恢复到同一动作。"""
    settings = Settings(
        _env_file=None, database_url=None, storage_dir=tmp_path,
        llm_provider="mock", vlm_provider="mock", asr_provider="mock",
        tts_provider="mock", ocr_provider="mock", omni_provider="mock",
    )
    with TestClient(create_app(settings)) as client:
        ids = client.portal.call(seed_demo, settings)
        assert len(ids) == 2
        assert client.portal.call(seed_demo, settings) == []
        courses = client.get("/api/v1/courses").raise_for_status().json()
        assert {course["title"] for course in courses} == {demo.course for demo in DEMOS}
        assert len(courses) == 2
        demo = DEMOS[demo_index]
        course = next(course for course in courses if course["title"] == demo.course)
        course_url = f"/api/v1/courses/{course['id']}"
        lessons = client.get(f"{course_url}/lessons").raise_for_status().json()
        assert [item["title"] for item in lessons] == [demo.title]
        lesson_url = f"/api/v1/lessons/{lessons[0]['id']}"
        lesson = client.get(lesson_url).raise_for_status().json()
        assert lesson["status"] == "ready"
        assert lesson["slide_count"] == lesson["transcript_count"] == 4
        assert lesson["confusion_markers"][0]["note"] == demo.marker
        assert client.get(lesson["slides"][0]["image_url"]).content.startswith(b"\x89PNG")
        if demo.subject == "math":
            assert lesson["board_photos"][0]["captured_at_ms"] == 14000
        nodes = client.get(f"{lesson_url}/script").raise_for_status().json()
        assert {node["source_type"] for node in nodes} == {"teacher_original", "ai_expansion"}
        actions = [action for node in nodes for action in node["actions_json"]]
        tool = "sympy" if demo.subject == "math" else "c_compiler"
        badge_status = {
            "ok": "verified", "blocked": "warning", "missing": "tool_unavailable",
        }[c_runner_state]
        expected_status = "verified" if demo.subject == "math" else badge_status
        run_status = {
            "ok": "verified", "blocked": "runner_error", "missing": "tool_unavailable",
        }[c_runner_state]
        assert any(
            action["type"] == "verify_badge"
            and action["payload"]["tool"] == tool
            and action["payload"]["status"] == expected_status
            for action in actions
        )
        if demo.subject == "programming":
            run = next(action["payload"]["run_output"] for action in actions
                       if action["type"] == "code_action")
            if c_runner_state == "ok":
                assert run["compiled"] and run["exit_code"] == 0
                assert run["stdout"] == "20\n"
            else:
                assert not run["compiled"] and run["status"] == run_status
        session = client.post(
            f"{lesson_url}/sessions", json={"mode": "continuous"},
        ).raise_for_status().json()
        url = f"/api/v1/sessions/{session['id']}"
        client.post(f"{url}/next").raise_for_status()
        stream = client.get(f"{url}/stream").raise_for_status()
        assert stream.headers["content-type"].startswith("text/event-stream")
        events = [
            json.loads(line.removeprefix("data: ")) for line in stream.text.splitlines()
            if line.startswith("data: ")
        ]
        assert events[1]["node_id"] == nodes[1]["id"]
        branch = client.post(
            f"{url}/interrupt", json={"question": demo.marker, "action_index": 1},
        ).raise_for_status().json()
        snapshot = branch["session"]["mainline_snapshot_json"]
        assert (snapshot["node_index"], snapshot["action_index"]) == (1, 1)
        assert branch["actions"][0]["type"] == "branch_enter"
        resumed = client.post(f"{url}/resume").raise_for_status().json()
        assert resumed["actions"][0]["type"] == "branch_resume"
        assert resumed["session"]["current_node_index"] == 1
        assert resumed["session"]["current_action_index"] == 1
        next_actions = client.post(f"{url}/next").raise_for_status().json()["actions"]
        assert next_actions[0]["action_id"] == events[1]["action_id"]
        points = client.get(f"{course_url}/weak-points").raise_for_status().json()
        assert any(point["id"] == branch["weak_point"]["id"] for point in points)

