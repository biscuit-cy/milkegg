"""供离线重建验收使用的匿名双轨示例。"""

import json
import re

from app.providers.demo_teaching import demo_script

_FILLER_RE = re.compile(
    r"(?:那个|那么|就是说|就是|然后|的话|对吧|是不是|你看|大家看|啊|呃|呢|吧|嘛|嗯)+"
)
_SPLIT_RE = re.compile(r"[，。！？；：、,\.!?;:\s]+")


def _extract_keywords(text: str, limit: int = 3) -> list[str]:
    """从原始转写或课件文字中提取简短关键词，避免整句照搬。"""
    cleaned = _FILLER_RE.sub(" ", text)
    tokens: list[str] = []
    for raw in _SPLIT_RE.split(cleaned):
        item = raw.strip()
        if len(item) < 2:
            continue
        snippet = item[:8]
        if snippet not in tokens:
            tokens.append(snippet)
        if len(tokens) >= limit:
            break
    return tokens


def _synthesize_original_prose(transcript: str, slide_text: str, board_text: str) -> str:
    """用 AI 助教口吻概括老师本段授课脉络，绝不逐字拼接原始口语碎片。"""
    keywords = _extract_keywords(transcript) or _extract_keywords(slide_text) or _extract_keywords(
        board_text
    )
    if len(keywords) >= 2:
        joined = "」与「".join(keywords[:3])
        return (
            f"我们先顺着老师的课堂节奏看这一步：核心是把「{joined}」串起来，"
            "先明确条件再把推导推进下去。"
        )
    if keywords:
        return f"这一段老师重点带大家把握「{keywords[0]}」，先把关键条件立住再继续推导。"
    return "这一段我们跟着老师的板书节奏，先把当前环节的条件和思路理清楚。"


def mock_script(prompt: str) -> str:
    """基于课堂上下文综合生成带真实校验的双轨示例脚本。"""
    context, _ = json.JSONDecoder().raw_decode(prompt.split("\n", 1)[1])
    window = context["window"]
    transcript = " ".join(segment["text"] for segment in window["transcript"])
    slide = window["slide"] or {}
    board = " ".join(item["summary"] or item["ocr"] for item in window["board"])
    spoken_original = _synthesize_original_prose(
        transcript,
        str(slide.get("text") or ""),
        board,
    )
    original = {
        "title": "课堂原讲脉络",
        "source_type": "teacher_original",
        "actions": [{"type": "speak", "payload": {"text": spoken_original}}],
    }
    demo = demo_script(context, original)
    if demo is not None:
        return demo
    expansion = {
        "title": "分步拆解与校验",
        "source_type": "ai_expansion",
        "actions": [{
            "type": "speak",
            "payload": {
                "text": "接着把这里的跳步补齐：先看清已知条件，再逐项验证结论是否成立。",
            },
        }],
    }
    if context["subject_type"] == "math":
        expansion["math_checks"] = [{
            "operation": "integral", "expression": "sqrt(1-x**2)",
            "lower": "0", "upper": "1", "expected": "pi/4",
        }]
        expansion["actions"].append({"type": "whiteboard_draw", "payload": {
            "op": "append_latex", "group_id": "practice",
            "latex": r"\int_0^1\sqrt{1-x^2}\,dx=\frac{\pi}{4}",
            "caption": "先识别单位圆，再取第一象限面积。",
        }})
    elif context["subject_type"] == "programming":
        expansion["actions"].append({
            "type": "code_action", "expected_stdout": "20\n",
            "payload": {
                "op": "load_code", "language": "c", "filename": "pointer.c",
                "code": '#include <stdio.h>\nint main(void) { int a[] = {10, 20}; '
                        'int *p = a; printf("%d\\n", *(p+1)); return 0; }',
            },
        })
    return json.dumps({"nodes": [original, expansion]}, ensure_ascii=False)
