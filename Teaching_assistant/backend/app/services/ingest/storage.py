"""校验、并发锁和管理素材路径。"""

import asyncio
import threading
from pathlib import Path, PureWindowsPath
from weakref import WeakKeyDictionary

from fastapi import HTTPException, UploadFile

_LOCK_GUARD = threading.Lock()
_LESSON_LOCKS: WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, asyncio.Lock]] = (
    WeakKeyDictionary()
)


def lesson_ingest_lock(lesson_id: str) -> asyncio.Lock:
    """按当前事件循环与课堂 ID 返回串行化入库锁。"""
    loop = asyncio.get_running_loop()
    with _LOCK_GUARD:
        per_loop = _LESSON_LOCKS.setdefault(loop, {})
        lock = per_loop.get(lesson_id)
        if lock is None:
            lock = asyncio.Lock()
            per_loop[lesson_id] = lock
        return lock


def resolve_file(root: Path, subpath: str) -> Path:
    """在存储根目录内解析相对路径。"""
    parts = subpath.replace("\\", "/").split("/")
    if any(part in ("", ".", "..") for part in parts) or "\x00" in subpath or ":" in subpath:
        raise HTTPException(400, "非法素材路径")
    if PureWindowsPath(subpath).is_absolute():
        raise HTTPException(400, "非法素材路径")
    root = root.resolve()
    try:
        target = (root / subpath).resolve()
    except (OSError, RuntimeError) as exc:
        raise HTTPException(400, "非法素材路径") from exc
    if not target.is_relative_to(root):
        raise HTTPException(403, "禁止访问该路径")
    return target


async def upload_bytes(file: UploadFile, limit_mb: int) -> bytes:
    """有界读取上传素材。"""
    limit = limit_mb * 1024 * 1024
    content = await file.read(limit + 1)
    if len(content) > limit:
        raise HTTPException(413, "素材超过大小限制")
    if not content:
        raise HTTPException(422, "素材为空")
    return content
