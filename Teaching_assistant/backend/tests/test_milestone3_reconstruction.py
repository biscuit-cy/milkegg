"""验证双轨重建与真实确定性工具闭环。"""

import json
import shutil
from time import monotonic

import pytest
from fastapi.testclient import TestClient

from app.providers.mock import MockLLMProvider
from app.providers.reconstruction_mock import mock_script
from app.verifiers import code_verifier
from app.verifiers.code_verifier import CodeRequest, verify_code
from app.verifiers.math_verifier import MathRequest, verify_math

POINTER = (
    '#include <stdio.h>\nint main(void) { int a[] = {10, 20}; int *p = a; '
    'printf("%d\\n", *(p + 1)); return 0; }'
)


@pytest.mark.parametrize(("data", "verified"), [
    ({"operation": "integral", "expression": "sqrt(1-x**2)", "expected": "pi/4",
      "lower": "0", "upper": "1"}, True),
    ({"operation": "integral", "expression": "sqrt(1-x**2)", "expected": "pi/2",
      "lower": "0", "upper": "1"}, False),
    ({"operation": "equivalence", "expression": "__import__('os')", "expected": "0"}, False),
    ({"operation": "derivative", "expression": "x**2", "expected": "2*x"}, True),
    ({"operation": "integral", "expression": "x", "expected": "x**2/2+3"}, True),
    ({"operation": "limit", "expression": "sin(x)/x", "expected": "1"}, True),
])
def test_math(data: dict[str, str], verified: bool) -> None:
    """验算四种操作并拒绝错误结论及注入。"""
    result = verify_math(MathRequest.model_validate(data))
    assert result.verified is verified, result
    if data["expression"].startswith("__"):
        assert result.actual is None


def require_c_runner(state: str, *, execute: bool = True) -> None:
    """本机无法真实编译并运行 C 示例时跳过，避免把环境限制误判为代码缺陷。"""
    if state == "missing":
        pytest.skip("本机未安装 gcc")
    if execute and state == "blocked":
        pytest.skip("系统应用控制策略拦截刚编译出的可执行文件，无法真实运行 C 示例")


def test_c_pointer(c_runner_state: str) -> None:
    """用本机 gcc 运行指针示例。"""
    require_c_runner(c_runner_state)
    result = verify_code(CodeRequest(language="c", code=POINTER))
    assert result.compiled and result.exit_code == 0, result
    assert result.stdout == "20\n"


@pytest.mark.parametrize("field", ["operation", "check_type"])
def test_math_alias(classroom: tuple[TestClient, str], field: str) -> None:
    """接受前端和原有客户端使用的操作字段。"""
    client, _ = classroom
    response = client.post("/api/v1/verifiers/math", json={
        field: "derivative", "expression": "x**2", "expected": "2*x",
    })
    assert response.status_code == 200, response.text
    assert response.json()["verified"]


def test_c_pointer_byte_step(c_runner_state: str) -> None:
    """用 GCC 执行带显式类型转换的指针字节差示例。"""
    require_c_runner(c_runner_state)
    result = verify_code(CodeRequest(
        language="c",
        code=(
            '#include <stdio.h>\n#include <stddef.h>\n#include <stdlib.h>\n'
            'int main(void) { int arr_len = 2; int a[2] = {10, 20}; int *p = a; '
            'printf("step bytes = %zu\\n", (size_t)((char *)(p + 1) - (char *)p)); '
            'printf("%d %i %u %ld %c %f %.2f %p %%\\n", arr_len, 2, (unsigned)2, '
            '(long)2, 65, 2.0, 2.0, (void *)p); return 0; }'
        ),
    ))
    assert result.status == "verified", result
    assert result.stdout.splitlines()[0] == "step bytes = 4"


@pytest.mark.parametrize("statement", [
    'int arr__len = 0;', 'printf("%n", &value);',
    'system("example");', 'popen("example", "r");', 'execl("example");',
])
def test_c_rejects_disallowed_statements(c_runner_state: str, statement: str) -> None:
    """保留标识符、危险调用和格式化写入仍被拦截。"""
    require_c_runner(c_runner_state, execute=False)
    result = verify_code(CodeRequest(
        language="c",
        code=f"#include <stdlib.h>\nint main(void) {{ int value = 0; {statement} return 0; }}",
    ))
    assert result.status == "rejected"


@pytest.mark.parametrize(("language", "code"), [
    ("c", "int main(void) { while (1) {} }"),
    ("python", "while True:\n    pass"),
])
def test_timeout(c_runner_state: str, language: str, code: str) -> None:
    """终止两个语言的死循环。"""
    if language == "c":
        require_c_runner(c_runner_state)
    start = monotonic()
    result = verify_code(CodeRequest.model_validate({"language": language, "code": code}))
    assert result.status == "timeout", result
    assert monotonic() - start < 5


@pytest.mark.parametrize("subject", ["math", "programming"])
def test_rebuild(
    classroom: tuple[TestClient, str], monkeypatch: pytest.MonkeyPatch, subject: str,
) -> None:
    """通过 API 验证真实失败反馈、修正、双轨及重建替换。"""
    client, _ = classroom
    course = client.post("/api/v1/courses", json={
        "title": "匿名示例课", "subject_type": subject, "syllabus_text": "示例考纲",
    }).json()
    lesson = client.post(f"/api/v1/courses/{course['id']}/lessons", json={
        "title": "示例课堂",
    }).json()
    url = f"/api/v1/lessons/{lesson['id']}"
    assert client.post(f"{url}/reconstruct").status_code == 409
    assert client.post(f"{url}/upload/audio", json={"segments": [
        {"start_ms": 0, "end_ms": 2000, "text": "授课教师A讲解关键步骤"},
    ]}).status_code == 200
    assert client.post(f"{url}/confusion-markers", json={"timestamp_ms": 500}).status_code == 200
    aligned = client.post(f"{url}/align")
    assert aligned.status_code == 200, aligned.text
    calls = []

    async def generate(self: MockLLMProvider, prompt: str) -> str:
        calls.append(prompt)
        draft = json.loads(mock_script(prompt))
        node = draft["nodes"][1]
        retry = "请修正下列确定性校验失败" in prompt
        if subject == "math" and not retry:
            node["math_checks"][0]["expected"] = "pi/2"
        if subject == "programming":
            node["actions"][1] = {
                "type": "code_action", "expected_stdout": "20\n",
                "payload": {
                    "op": "load_code", "language": "python", "filename": "example.py",
                    "code": "print(20)" if retry else "print(10)",
                },
            }
        return json.dumps(draft)

    monkeypatch.setattr(MockLLMProvider, "generate", generate)
    response = client.post(f"{url}/reconstruct")
    assert response.status_code == 200, response.text
    assert len(calls) == 2
    assert ("pi/4" if subject == "math" else "output_mismatch") in calls[1]
    original, expansion = response.json()
    assert original["source_type"] == "teacher_original"
    assert original["actions_json"][0]["teacher_audio_ref"] == {"start_ms": 0, "end_ms": 2000}
    assert expansion["source_type"] == "ai_expansion"
    assert expansion["has_confusion_marker"]
    actions = {item["type"]: item for item in expansion["actions_json"]}
    assert actions["verify_badge"]["payload"]["status"] == "corrected"
    assert "checkpoint_pause" in actions
    if subject == "programming":
        assert actions["code_action"]["payload"]["run_output"]["stdout"] == "20\n"
    assert client.get(url).json()["status"] == "ready"
    assert client.get(f"{url}/script").json() == response.json()
    response = client.post(f"{url}/reconstruct")
    assert response.status_code == 200, response.text
    assert [item["node_index"] for item in client.get(f"{url}/script").json()] == [0, 1]


def test_verifier_routes_and_unavailable(
    classroom: tuple[TestClient, str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """独立端点分别处理正常计算、缺少 gcc 和危险操作。"""
    client, _ = classroom
    monkeypatch.setattr(shutil, "which", lambda _: None)
    response = client.post("/api/v1/verifiers/code", json={"language": "c", "code": POINTER})
    assert response.json()["status"] == "tool_unavailable"
    response = client.post("/api/v1/verifiers/code", json={
        "language": "python", "code": 'print(open("private.txt").read())',
    })
    assert response.json()["status"] == "rejected"
    response = client.post("/api/v1/verifiers/math", json={
        "operation": "equivalence", "expression": "x+x", "expected": "2*x",
    })
    assert response.json()["verified"]


def test_code_sandbox_settings_are_honored(monkeypatch: pytest.MonkeyPatch) -> None:
    """关闭沙箱返回工具不可用，输出上限与超时配置真正传入运行器。"""
    settings = code_verifier.get_settings()
    monkeypatch.setattr(
        code_verifier, "get_settings",
        lambda: settings.model_copy(update={"enable_code_sandbox": False}),
    )
    disabled = verify_code(CodeRequest(language="python", code="print(1)"))
    assert disabled.status == "tool_unavailable"
    monkeypatch.setattr(
        code_verifier, "get_settings",
        lambda: settings.model_copy(update={"code_sandbox_max_output_chars": 4}),
    )
    trimmed = verify_code(CodeRequest(language="python", code='print("abcdefgh")'))
    assert trimmed.status == "verified", trimmed
    assert trimmed.stdout == "abcd"
