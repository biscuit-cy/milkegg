"""零成本、确定性的离线适配器。"""

import json
from asyncio import to_thread
from pathlib import Path

from PIL import Image, UnidentifiedImageError

from app.providers.base import OCRResult, Speech, Transcript
from app.providers.reconstruction_mock import mock_script
from app.schemas.actions import WordTiming


def _mock_lesson_outline(prompt: str) -> str:
    """为多窗口重建生成离线全局教案大纲。"""
    context = json.loads(prompt.split("\n", 1)[1])
    windows = context.get("windows") or []
    plans = []
    for idx, item in enumerate(windows):
        focus = (
            item.get("slide_summary")
            or item.get("board_summary")
            or item.get("transcript_summary")
            or f"第 {idx + 1} 段课堂推导"
        )
        plans.append({
            "window_index": item.get("window_index", idx),
            "focus": str(focus)[:80],
            "role_in_derivation": "承接前文条件并推进本段核心推理",
            "transition_from_prev": (
                "接着上一步的推导继续往下看" if idx > 0 else "从本节核心问题切入"
            ),
            "bridge_to_next": "为后续例题与性质归纳做好铺垫",
            "avoid_repeating": (
                []
                if idx == 0
                else [str(windows[idx - 1].get("slide_summary") or "")[:30]]
            ),
        })
    return json.dumps({
        "teacher_persona": {
            "lecture_style": "紧扣例题与板书脉络，语言自然口语化且重视条件检查",
            "notation_habits": "先写已知条件与目标式，再逐步展开变形",
        },
        "window_plans": plans,
    }, ensure_ascii=False)


def _mock_branch_qa(prompt: str) -> str:
    """处理支线追问，按需返回纯文本或带板书绘制指令的 JSON。"""
    context = json.loads(prompt.split("\n", 1)[1])
    question, concept = context["question"], context["concept"]
    if "换元" in concept or "上下限" in question:
        explanation = "先把原来的两个端点分别代入换元关系，求出新变量的上下限，再做积分。"
    elif "指针" in concept or "指针" in question:
        explanation = "先看指针指向的元素类型。指针加一会移到下一个同类型元素。"
    elif context.get("teacher_text"):
        explanation = f"先看课堂的这一步。{context['teacher_text'][0]}"
    else:
        explanation = f"先找出「{concept}」这一步的已知条件，再逐项检查推导。"
    student_note = str(context.get("student_board_summary") or "").strip()
    if student_note:
        explanation = f"结合你在黑板上画的图示，{explanation}"
    answer = f"你问到「{question}」。{explanation}"
    if not context.get("allow_board_draw"):
        return answer

    if "换元" in concept or "上下限" in question or "积分" in concept or "极限" in question:
        draw: dict[str, str] = {
            "op": "append_latex",
            "group_id": "branch_qa",
            "latex": r"\int_a^b f(g(x))g'(x)\,dx = \int_{g(a)}^{g(b)} f(u)\,du",
            "caption": f"针对「{question[:24]}」补充板书",
        }
    else:
        draw = {
            "op": "append_text",
            "group_id": "branch_qa",
            "text": explanation[:72],
            "caption": f"针对「{question[:24]}」补充板书",
        }
    return json.dumps({"answer": answer, "whiteboard_draws": [draw]}, ensure_ascii=False)


class MockLLMProvider:
    """模拟文本推理。"""

    async def generate(self, prompt: str) -> str:
        """返回可辨识的离线文本。"""
        if prompt.startswith("LESSON_OUTLINE_V1\n"):
            return _mock_lesson_outline(prompt)
        if prompt.startswith("RECONSTRUCT_LESSON_V1\n"):
            return mock_script(prompt)
        if prompt.startswith("BRANCH_QA_V1\n"):
            return _mock_branch_qa(prompt)
        if prompt.startswith("CHECKPOINT_EVAL_V1\n"):
            context = json.loads(prompt.split("\n", 1)[1])
            expected = context["expected_concepts"] or [
                line for line in context["explanation"] if line.strip()
            ]
            answer = context["answer"].strip().casefold()
            return "CORRECT" if any(answer == item.strip().casefold() for item in expected) else (
                "INCORRECT"
            )
        return f"模拟讲解：{prompt}"


class MockVLMProvider:
    """模拟图像理解。"""

    @staticmethod
    def _read_dimensions(image_path: Path) -> tuple[int, int] | None:
        try:
            with Image.open(image_path) as image:
                return image.size
        except (OSError, UnidentifiedImageError, ValueError):
            return None

    async def describe(self, image_path: Path, prompt: str) -> str:
        """返回离线板书描述，避免回显长指令文本。"""
        if not image_path.is_file():
            return f"模拟板书：{prompt}"
        size = await to_thread(self._read_dimensions, image_path)
        if size is not None:
            width, height = size
            return f"模拟板书：已识别图像（{width}x{height}），包含公式推导与课堂要点。"
        return "模拟板书：已识别图像内容，包含公式推导与课堂要点。"


class MockASRProvider:
    """模拟录音转写。"""

    async def transcribe(self, audio_path: Path) -> list[Transcript]:
        """生成可供时间轴处理的示例片段。"""
        return [{"start_ms": 0, "end_ms": 2000, "text": "示例课堂讲解", "confidence": 1.0}]


class MockTTSProvider:
    """模拟语音合成。"""

    async def synthesize(self, text: str, output_path: Path) -> Speech:
        """返回离线字幕时间，音频路径为空。"""
        timings = [
            WordTiming(text=word, offset_ms=index * 300, duration_ms=300)
            for index, word in enumerate(text.split())
        ]
        return {"audio_path": None, "duration_ms": len(timings) * 300, "word_timings": timings}


class MockOCRProvider:
    """模拟文字识别。"""

    async def recognize(self, image_path: Path) -> OCRResult:
        """返回匿名板书文字。"""
        return {"text": "示例板书", "confidence": 1.0}


class MockOmniProvider:
    """模拟多模态推理。"""

    async def infer(self, prompt: str, media_paths: tuple[Path, ...] = ()) -> str:
        """返回离线多模态回复。"""
        return f"模拟多模态讲解：{prompt}"
