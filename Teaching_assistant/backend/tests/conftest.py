"""跨里程碑复用的匿名课堂夹具。"""

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app


@pytest.fixture
def classroom(tmp_path: Path) -> Iterator[tuple[TestClient, str]]:
    """创建独立的匿名课堂。"""
    settings = Settings(_env_file=None, storage_dir=tmp_path / "storage")
    with TestClient(create_app(settings)) as client:
        course = client.post("/api/v1/courses", json={"title": "高等数学示例课"}).json()
        lesson = client.post(
            f"/api/v1/courses/{course['id']}/lessons", json={"title": "示例课堂"},
        ).json()
        yield client, f"/api/v1/lessons/{lesson['id']}"
