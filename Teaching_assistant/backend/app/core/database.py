"""提供异步数据库连接与会话。"""

from collections.abc import AsyncIterator
from pathlib import Path

from fastapi import Request
from sqlalchemy import URL, Connection, event, make_url
from sqlalchemy.engine.interfaces import DBAPIConnection
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.pool import ConnectionPoolEntry

from app.core.config import BACKEND_DIR, Settings


class Base(DeclarativeBase):
    """ORM 映射基类。"""


def _enable_foreign_keys(
    connection: DBAPIConnection, connection_record: ConnectionPoolEntry
) -> None:
    cursor = connection.cursor()
    try:
        cursor.execute("PRAGMA foreign_keys=ON")
    finally:
        cursor.close()


def build_engine(settings: Settings) -> AsyncEngine:
    """创建存储目录并初始化连接引擎。"""
    settings.storage_path.mkdir(parents=True, exist_ok=True)
    url = (
        make_url(settings.database_url)
        if settings.database_url
        else URL.create("sqlite+aiosqlite", database=str(settings.storage_path / "tutor.db"))
    )
    if url.get_backend_name() == "sqlite":
        if url.database and url.database != ":memory:" and not url.query.get("uri"):
            path = (BACKEND_DIR / Path(url.database)).resolve()
            path.parent.mkdir(parents=True, exist_ok=True)
            url = url.set(database=str(path))
        engine = create_async_engine(url)
        event.listen(engine.sync_engine, "connect", _enable_foreign_keys)
        return engine
    return create_async_engine(url)


def _migrate_sqlite_columns(connection: Connection) -> None:
    """在既有 SQLite 数据库上幂等补齐新增列。"""
    if connection.dialect.name != "sqlite":
        return

    def _columns(table: str) -> set[str]:
        rows = connection.exec_driver_sql(f"PRAGMA table_info({table})").fetchall()
        return {str(row[1]) for row in rows}

    transcript_cols = _columns("transcript_segments")
    if transcript_cols and "audio_id" not in transcript_cols:
        connection.exec_driver_sql(
            "ALTER TABLE transcript_segments "
            "ADD COLUMN audio_id VARCHAR(36) REFERENCES lesson_audios(id) ON DELETE SET NULL"
        )
        connection.exec_driver_sql(
            "CREATE INDEX IF NOT EXISTS ix_transcript_segments_audio_id "
            "ON transcript_segments (audio_id)"
        )

    board_cols = _columns("board_photos")
    if board_cols and "photo_index" not in board_cols:
        connection.exec_driver_sql(
            "ALTER TABLE board_photos ADD COLUMN photo_index INTEGER NOT NULL DEFAULT 0"
        )

    slide_cols = _columns("slide_pages")
    if slide_cols:
        if "source_format" not in slide_cols:
            connection.exec_driver_sql(
                "ALTER TABLE slide_pages ADD COLUMN source_format TEXT NOT NULL DEFAULT 'unknown'"
            )
        if "width_px" not in slide_cols:
            connection.exec_driver_sql("ALTER TABLE slide_pages ADD COLUMN width_px INTEGER")
        if "height_px" not in slide_cols:
            connection.exec_driver_sql("ALTER TABLE slide_pages ADD COLUMN height_px INTEGER")


async def init_db(engine: AsyncEngine) -> None:
    """创建尚未存在的 ORM 表并幂等执行 SQLite 列迁移。"""
    import app.models  # noqa: F401

    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
        await connection.run_sync(_migrate_sqlite_columns)


async def get_db(request: Request) -> AsyncIterator[AsyncSession]:
    """为当前请求提供独立会话。"""
    async with request.app.state.session_factory() as session:
        yield session
