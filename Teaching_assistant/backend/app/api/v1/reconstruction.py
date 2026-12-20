"""双轨脚本重建及确定性工具端点。"""

from fastapi import APIRouter, HTTPException, Request

from app.api.v1.ingest import ExistingLesson
from app.api.v1.routes import Database
from app.models import LessonScriptNode
from app.schemas.reconstruction import ScriptNodeRead
from app.services.reconstruction import builder
from app.verifiers.code_verifier import CodeRequest, CodeResult, verify_code
from app.verifiers.math_verifier import MathRequest, MathResult, verify_math

router = APIRouter(prefix="/api/v1", tags=["双轨重建与校验"])


@router.post("/lessons/{lesson_id}/reconstruct", response_model=list[ScriptNodeRead])
async def reconstruct(request: Request, lesson: ExistingLesson, db: Database
                      ) -> list[LessonScriptNode]:
    """按当前对齐结果重建并替换课堂脚本。"""
    try:
        return await builder.rebuild(db, lesson, request.app.state.providers.llm)
    except builder.ReconstructionError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error


@router.get("/lessons/{lesson_id}/script", response_model=list[ScriptNodeRead])
async def get_script(lesson: ExistingLesson, db: Database) -> list[LessonScriptNode]:
    """读取按节点序号排列的课堂脚本。"""
    return await builder.list_script(db, lesson.id)


@router.post("/verifiers/math")
def math_verification(data: MathRequest) -> MathResult:
    """验算公式、导数、积分或极限。"""
    return verify_math(data)


@router.post("/verifiers/code")
def code_verification(data: CodeRequest) -> CodeResult:
    """编译及运行课堂代码并返回结果。"""
    return verify_code(data)
