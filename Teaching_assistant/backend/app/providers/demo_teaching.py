"""演示课堂的分步板书与理解检查。"""

import json
from typing import Any

MATH_STEPS = (
    ("观察根式", "根式包含一减平方。先把被积函数写下来，下一步找能化简它的换元。",
     r"I=\int_0^1\sqrt{1-x^2}\,dx"),
    ("换元上下限", "上下限表示同一段区间的端点。换变量后，要用新变量重新表示这两个位置。",
     r"x=\sin t,\quad dx=\cos t\,dt,\quad x:0\to1\ \Longrightarrow\ t:0\to\pi/2"),
    ("余弦的符号", "平方根取非负值。当前角度都在第一象限或边界，因此余弦大于等于零。",
     r"\sqrt{1-\sin^2t}=|\cos t|=\cos t\quad(0\le t\le\pi/2)"),
    ("积分结果", "对余弦平方降幂。代入端点后正弦项相消，只剩角度区间长度的一半。",
     r"I=\int_0^{\pi/2}\frac{1+\cos(2t)}2\,dt=\frac{\pi}{4}"),
)

C_STEPS = (
    ("首元素地址", "初始化时 p 指向 a 的第一个元素。此时 *p 的值为 10。"),
    ("指针步长", "指针加一的单位是元素。对 int 指针，字节步长是 sizeof(int)。"),
    ("解引用与输出", "先移动到下一个元素，再取出这个位置的整数。观察编译运行得到的输出。"),
    ("尾后指针", "三个元素的数组允许构造尾后指针。遍历到这个位置就应停止读取。"),
)


def demo_script(context: dict[str, Any], original: dict[str, Any]) -> str | None:
    """按演示时间段生成与原讲对应的补充动作。"""
    title = context.get("lesson_title")
    is_math = title == "第3讲：定积分的换元积分法"
    if not is_math and title != "第5讲：指针与数组入门":
        return None
    index = min(context["window"]["start_ms"] // 12000, 3)
    name, explanation, *formula = (MATH_STEPS if is_math else C_STEPS)[index]
    original["title"] = name
    original["concept_tags"] = [name]
    actions = [{"type": "speak", "payload": {"text": explanation}}]
    expansion: dict[str, Any] = {
        "title": name, "source_type": "ai_expansion", "concept_tags": [name], "actions": actions,
    }
    if formula:
        actions.append({"type": "whiteboard_draw", "payload": {
            "op": "append_latex", "group_id": "substitution",
            "latex": formula[0], "caption": name,
        }})
    if not is_math and index == 0:
        actions.append({"type": "speak", "payload": {
            "text": "对照第一页，p 保存 a[0] 的地址。写成 *p 时，才会读取这个地址上的值。",
        }})
    if is_math and index == 3:
        expansion["math_checks"] = [{
            "operation": "integral", "expression": "sqrt(1-x**2)",
            "lower": "0", "upper": "1", "expected": "pi/4",
        }, {
            "operation": "integral", "expression": "cos(t)**2", "variable": "t",
            "lower": "0", "upper": "pi/2", "expected": "pi/4",
        }]
    if not is_math and index == 2:
        actions.append({"type": "code_action", "expected_stdout": "20\n", "payload": {
            "op": "load_code", "language": "c", "filename": "pointer_demo.c",
            "code": '#include <stdio.h>\nint main(void) {\n'
                    '    int a[] = {10, 20, 30};\n    int *p = a;\n'
                    '    printf("%d\\n", *(p + 1));\n    return 0;\n}\n',
            "highlight_lines": [4, 5],
        }})
    if index == 1:
        prompt, hint, concepts = (
            ("若 x 的上限变成 1/2，t 的上限是多少？", "想想哪个锐角的正弦等于 1/2。",
             ["pi/6", "30度", "π/6"]) if is_math else
            ("p + 1 跨过几个 int 元素？", "指针加法按所指元素的类型计算步长。",
             ["1", "一个", "1个"])
        )
        actions.append({"type": "checkpoint_pause", "payload": {
            "prompt": prompt, "hint": hint, "expected_concepts": concepts,
        }})
    return json.dumps({"nodes": [original, expansion]}, ensure_ascii=False)
