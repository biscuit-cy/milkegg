"""验证里程碑零的启动、数据库、接口及模型适配器。"""

from collections.abc import Iterator
from pathlib import Path
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import inspect

from app.core.config import Settings
from app.providers import get_providers
from app.schemas.actions import TeachingAction

CAPABILITIES = ("llm", "vlm", "asr", "tts", "ocr", "omni")
SECRET = "synthetic-key-for-testing"


@pytest.fixture
def settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Settings:
    """为每个测试创建隔离的配置。"""
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)
    return Settings(
        _env_file=None,
        storage_dir=tmp_path / "storage",
        llm_api_key=SECRET,
        vlm_api_key=SECRET,
        asr_api_key=SECRET,
        tts_api_key=SECRET,
        omni_api_key=SECRET,
    )


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    """运行应用的完整启动与关闭周期。"""
    from app.main import create_app

    with TestClient(create_app(settings)) as test_client:
        yield test_client


def test_health_and_docs(client: TestClient) -> None:
    """健康检查仅公开运行配置，Swagger 可加载。"""
    response = client.get("/api/v1/health", headers={"Origin": "http://localhost:5173"})
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "http://localhost:5173"
    assert response.json() == {
        "status": "ok",
        "pipeline_mode": "layered",
        "providers": dict.fromkeys(CAPABILITIES, "mock"),
    }
    assert SECRET not in response.text
    assert client.get("/docs").status_code == 200
    assert {"/api/v1/health", "/api/v1/courses", "/api/v1/courses/{course_id}/lessons",
            "/api/v1/lessons/{lesson_id}"} <= client.get("/openapi.json").json()["paths"].keys()


async def test_all_tables(settings: Settings) -> None:
    """通过应用启动建表并从实际数据库确认全部表名。"""
    from app.main import create_app

    application = create_app(settings)
    async with application.router.lifespan_context(application):
        async with application.state.engine.connect() as connection:
            tables = await connection.run_sync(lambda conn: inspect(conn).get_table_names())
        assert set(tables) == {
            "courses",
            "lessons",
            "lesson_audios",
            "slide_pages",
            "board_photos",
            "transcript_segments",
            "confusion_markers",
            "alignment_links",
            "lesson_script_nodes",
            "teaching_sessions",
            "teaching_playback",
            "weak_points",
        }
        assert (settings.storage_path / "tutor.db").is_file()


def test_course_and_lesson(client: TestClient) -> None:
    """验证课程和课堂的创建、查询和按课程隔离。"""
    assert client.get("/api/v1/courses").json() == []
    course_response = client.post(
        "/api/v1/courses", json={"title": "高等数学示例课", "subject_type": "math"}
    )
    assert course_response.status_code == 201
    course = course_response.json()
    assert UUID(course["id"]).version == 4
    assert course["created_at"].endswith("Z")
    assert client.get("/api/v1/courses").json() == [course]
    other = client.post("/api/v1/courses", json={"title": "C语言示例课"}).json()

    url = f"/api/v1/courses/{course['id']}/lessons"
    assert client.get(url).json() == []
    response = client.post(url, json={"title": "示例课堂"})
    assert response.status_code == 201
    lesson = response.json()
    assert UUID(lesson["id"]).version == 4
    assert lesson["course_id"] == course["id"]
    assert lesson["status"] == "draft"
    assert client.get(url).json() == [lesson]
    assert client.get(f"/api/v1/courses/{other['id']}/lessons").json() == []
    detail = client.get(f"/api/v1/lessons/{lesson['id']}")
    assert detail.status_code == 200
    assert detail.json() == {
        **lesson,
        "slide_count": 0,
        "board_photo_count": 0,
        "transcript_count": 0,
        "confusion_marker_count": 0,
        "script_node_count": 0,
        "slides": [],
        "board_photos": [],
        "confusion_markers": [],
    }


@pytest.mark.parametrize(
    ("method", "path", "message"),
    [
        ("GET", "/courses/missing/lessons", "课程不存在"),
        ("POST", "/courses/missing/lessons", "课程不存在"),
        ("GET", "/lessons/missing", "课堂不存在"),
    ],
)
def test_not_found(client: TestClient, method: str, path: str, message: str) -> None:
    """未知课程和课堂返回统一的 404 响应。"""
    response = client.request(
        method, f"/api/v1{path}", json={"title": "示例课堂"} if method == "POST" else None
    )
    assert response.status_code == 404
    assert response.json() == {"detail": message}


async def test_mock_providers() -> None:
    """六种能力均可离线调用，未接入的配置会明确失败。"""
    settings = Settings(_env_file=None, **{f"{name}_provider": "mock" for name in CAPABILITIES})
    providers = get_providers(settings)
    for name in CAPABILITIES:
        assert type(getattr(providers, name)).__name__.startswith("Mock")
    path = Path("sample")
    assert await providers.llm.generate("示例") == "模拟讲解：示例"
    assert await providers.vlm.describe(path, "示例") == "模拟板书：示例"
    assert (await providers.asr.transcribe(path))[0]["end_ms"] == 2000
    assert (await providers.tts.synthesize("示例", path))["duration_ms"] == 300
    assert (await providers.ocr.recognize(path))["text"] == "示例板书"
    assert await providers.omni.infer("示例", (path,)) == "模拟多模态讲解：示例"
    with pytest.raises(ValueError, match="LLM"):
        get_providers(settings.model_copy(update={"llm_provider": "openai_compat"}))


def test_action_provenance_and_payload() -> None:
    """原讲动作需要原声，且载荷需与动作类型匹配。"""
    action = {
        "action_id": "act_001",
        "node_id": "node_001",
        "sequence": 1,
        "type": "ppt_focus",
        "source_type": "teacher_original",
        "payload": {"page_index": 1, "highlight_bbox": [0.1, 0.1, 0.8, 0.2]},
    }
    with pytest.raises(ValidationError):
        TeachingAction.model_validate(action)
    action["teacher_audio_ref"] = {"start_ms": 0, "end_ms": 1000}
    parsed = TeachingAction.model_validate(action)
    assert parsed.model_dump(mode="json")["payload"]["highlight_bbox"] == [0.1, 0.1, 0.8, 0.2]
    with pytest.raises(ValidationError):
        TeachingAction.model_validate({**action, "type": "speak"})
