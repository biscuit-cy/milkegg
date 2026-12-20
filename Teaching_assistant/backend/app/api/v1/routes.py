"""注册健康检查、课程和课堂端点。"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.models import Course, Lesson
from app.schemas.catalog import (
    CourseCreate,
    CourseRead,
    HealthResponse,
    LessonCreate,
    LessonDetailRead,
    LessonRead,
)
from app.services import catalog

router = APIRouter(prefix="/api/v1")
Database = Annotated[AsyncSession, Depends(get_db)]


@router.get("/health", tags=["系统"])
async def health(request: Request) -> HealthResponse:
    """返回运行模式和生效的适配器类型。"""
    settings = request.app.state.settings
    return HealthResponse(
        pipeline_mode=settings.pipeline_mode,
        providers=request.app.state.provider_types,
    )


@router.post("/courses", response_model=CourseRead, status_code=201, tags=["课程"])
async def create_course(data: CourseCreate, db: Database) -> Course:
    """创建课程。"""
    return await catalog.create_course(db, data)


@router.get("/courses", response_model=list[CourseRead], tags=["课程"])
async def list_courses(db: Database) -> list[Course]:
    """列出课程。"""
    return await catalog.list_courses(db)


async def require_course(course_id: str, db: Database) -> Course:
    """解析课程路径参数并处理缺失记录。"""
    course = await db.get(Course, course_id)
    if course is None:
        raise HTTPException(status_code=404, detail="课程不存在")
    return course


ExistingCourse = Annotated[Course, Depends(require_course)]


@router.post(
    "/courses/{course_id}/lessons", response_model=LessonRead, status_code=201, tags=["课堂"]
)
async def create_lesson(data: LessonCreate, course: ExistingCourse, db: Database) -> Lesson:
    """在指定课程下创建课堂。"""
    return await catalog.create_lesson(db, course.id, data)


@router.get("/courses/{course_id}/lessons", response_model=list[LessonRead], tags=["课堂"])
async def list_lessons(course: ExistingCourse, db: Database) -> list[Lesson]:
    """列出指定课程下的课堂。"""
    return await catalog.list_lessons(db, course.id)


@router.get("/lessons/{lesson_id}", tags=["课堂"])
async def get_lesson(request: Request, lesson_id: str, db: Database) -> LessonDetailRead:
    """获取课堂及其素材摘要。"""
    lesson = await db.get(Lesson, lesson_id)
    if lesson is None:
        raise HTTPException(status_code=404, detail="课堂不存在")
    return await catalog.lesson_detail(
        db,
        lesson,
        storage_path=request.app.state.settings.storage_path,
    )
