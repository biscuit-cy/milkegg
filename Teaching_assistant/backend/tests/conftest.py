"""跨里程碑复用的匿名课堂夹具。"""

import shutil
from collections.abc import Iterator
from functools import lru_cache
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app
from app.verifiers.code_verifier import CodeRequest, verify_code


@lru_cache(maxsize=1)
def _probe_c_runner() -> str:
    """探测本机能否真实编译并运行 C 示例：ok / missing / blocked。

    系统应用控制策略对未签名可执行文件的拦截存在抖动，连跑三次全部成功才判定为可用。
    """
    if not shutil.which("gcc"):
        return "missing"
    request = CodeRequest(language="c", code="int main(void) { return 0; }")
    statuses = {verify_code(request).status for _ in range(3)}
    if statuses == {"verified"}:
        return "ok"
    return "missing" if "tool_unavailable" in statuses else "blocked"


@pytest.fixture(scope="session")
def c_runner_state() -> str:
    """本机 C 运行器状态；blocked 表示系统策略拦截了刚编译出的可执行文件。"""
    return _probe_c_runner()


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
