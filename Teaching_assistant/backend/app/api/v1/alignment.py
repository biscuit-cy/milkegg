"""课堂时间轴的生成、读取与人工修正。"""

from fastapi import APIRouter, Request

from app.api.v1.ingest import ExistingLesson
from app.api.v1.routes import Database
from app.models import AlignmentLink
from app.schemas.alignment import AlignmentPatch, AlignmentRead, AlignmentResult
from app.schemas.catalog import ConfusionMarkerRead
from app.services.alignment import engine

router = APIRouter(prefix="/api/v1/lessons/{lesson_id}", tags=["时间轴"])


@router.post("/align")
async def align(request: Request, lesson: ExistingLesson, db: Database) -> AlignmentResult:
    """运行三段式对齐并返回打点关联。"""
    links, markers = await engine.run_alignment(
        db, lesson, request.app.state.providers, request.app.state.settings.storage_path,
    )
    return AlignmentResult(
        alignments=[AlignmentRead.model_validate(link) for link in links],
        confusion_markers=[ConfusionMarkerRead.model_validate(marker) for marker in markers],
    )


@router.get("/alignments", response_model=list[AlignmentRead])
async def get_alignments(lesson: ExistingLesson, db: Database) -> list[AlignmentLink]:
    """按起始时间返回对齐列表。"""
    return await engine.list_links(db, lesson.id)


@router.patch("/alignments", response_model=list[AlignmentRead])
async def patch_alignments(
    data: AlignmentPatch, lesson: ExistingLesson, db: Database,
) -> list[AlignmentLink]:
    """保存批量人工纠偏并返回完整列表。"""
    return await engine.patch_links(db, lesson.id, data.updates)

