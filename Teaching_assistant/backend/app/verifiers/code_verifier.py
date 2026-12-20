"""运行受限的课堂代码示例并回收临时资源。"""

import ast
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from typing import BinaryIO, Literal

from pydantic import BaseModel, Field

from app.core.config import get_settings


class CodeRequest(BaseModel):
    """课堂代码及可选预期输出。"""

    language: Literal["c", "python"]
    code: str = Field(max_length=16000)
    expected_stdout: str | None = Field(default=None, max_length=4000)


class CodeResult(BaseModel):
    """编译和运行的真实结果。"""

    compiled: bool = False
    exit_code: int = -1
    stdout: str = ""
    stderr: str = ""
    status: str
    summary: str


_PYTHON_CALLS = {"print", "range", "len", "abs", "min", "max", "sum", "int", "str"}
_PYTHON_NODES = (
    ast.Module, ast.Expr, ast.Assign, ast.AugAssign, ast.For, ast.While, ast.If, ast.Pass,
    ast.Break, ast.Continue, ast.Name, ast.Load, ast.Store, ast.Constant, ast.Call, ast.List,
    ast.Tuple, ast.Subscript, ast.Slice, ast.UnaryOp, ast.BinOp, ast.Compare, ast.BoolOp,
    ast.Add, ast.Sub, ast.Mult, ast.Div, ast.FloorDiv, ast.Mod, ast.USub, ast.UAdd, ast.Not,
    ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.And, ast.Or,
)
_C_TOKEN = re.compile(
    r'"(?:[^"\\\r\n]|\\[nrt"\\0])*"|[A-Za-z][A-Za-z0-9_]*|[0-9]+(?:\.[0-9]+)?|'
    r'[ \t\r\n]+|[{}();,=+*/%<>&|!\[\]-]'
)
_C_CALLS = {"if", "for", "while", "switch", "sizeof", "main", "printf", "puts", "putchar"}
_C_BLOCKED = {
    "asm", "volatile", "extern", "union", "goto", "typedef", "register", "restrict",
    "auto", "longjmp", "setjmp", "system", "popen",
}
_C_CAST_TYPES = {"char", "int", "long", "float", "double", "void", "size_t"}
_C_FORMAT = re.compile(r"%(?:[dicufp%]|ld|zu|\.[0-9]+f)")


def _allowed(data: CodeRequest) -> bool:
    if data.language == "python":
        try:
            tree = ast.parse(data.code)
        except (SyntaxError, ValueError, RecursionError):
            return False
        return all(
            isinstance(node, _PYTHON_NODES)
            and (not isinstance(node, ast.Name) or "_" not in node.id)
            and (
                not isinstance(node, ast.Call)
                or isinstance(node.func, ast.Name) and node.func.id in _PYTHON_CALLS
            )
            for node in ast.walk(tree)
        )

    if "\\\n" in data.code or "\\\r" in data.code or "??" in data.code:
        return False
    source = re.sub(
        r'"(?:[^"\\\r\n]|\\.)*"|//[^\r\n]*|/\*[\s\S]*?\*/',
        lambda match: match[0] if match[0].startswith('"') else " ",
        data.code,
    )
    source = re.sub(
        r"^[ \t]*#[ \t]*include[ \t]*<(?:stdio|stddef|stdlib)\.h>[ \t]*\r?$",
        "", source, flags=re.M,
    )
    tokens = _C_TOKEN.findall(source)
    if "".join(tokens) != source:
        return False
    tokens = [token for token in tokens if not token.isspace()]
    for index, token in enumerate(tokens):
        next_token = tokens[index + 1] if index + 1 < len(tokens) else ""
        if token in _C_BLOCKED or (
            token[0].isalpha() and ("__" in token or token.startswith("exec"))
        ):
            return False
        if next_token == "(" and token[0].isalpha() and token not in _C_CALLS:
            return False
        if token in {"printf", "puts", "putchar"} and next_token != "(":
            return False
        if token in {")", "]"} and next_token == "(":
            type_index = index - 1
            while type_index > 0 and tokens[type_index] == "*":
                type_index -= 1
            if (
                token != ")" or type_index < 1 or tokens[type_index - 1] != "("
                or tokens[type_index] not in _C_CAST_TYPES
            ):
                return False
        if token == "printf":
            arguments = tokens[index + 2:index + 4]
            if (
                len(arguments) != 2 or not arguments[0].startswith('"')
                or arguments[1] not in {",", ")"}
                or "%" in _C_FORMAT.sub("", arguments[0])
            ):
                return False
    return True


def _drain(pipe: BinaryIO, output: bytearray) -> None:
    with pipe:
        while chunk := pipe.read(8192):
            output.extend(chunk[:max(0, 16000 - len(output))])


def _run(
    command: list[str], directory: Path, *, timeout_seconds: float, max_output_chars: int,
) -> tuple[int, str, str, bool]:
    environment = {
        key: value for key, value in os.environ.items()
        if key.upper() in {"PATH", "SYSTEMROOT", "WINDIR"}
    }
    environment.update({name: str(directory) for name in ("TEMP", "TMP", "TMPDIR")})
    with subprocess.Popen(
        command, cwd=directory, env=environment, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, shell=False,
    ) as process:
        assert process.stdout is not None and process.stderr is not None
        stdout, stderr = bytearray(), bytearray()
        readers = [
            Thread(target=_drain, args=(pipe, buffer))
            for pipe, buffer in ((process.stdout, stdout), (process.stderr, stderr))
        ]
        for reader in readers:
            reader.start()
        timed_out = False
        try:
            process.wait(timeout=timeout_seconds)
        except subprocess.TimeoutExpired:
            timed_out = True
            process.kill()
            process.wait()
        for reader in readers:
            reader.join()
        return (
            process.returncode,
            stdout.decode("utf-8", errors="replace").replace("\r\n", "\n")[:max_output_chars],
            stderr.decode("utf-8", errors="replace").replace("\r\n", "\n")[:max_output_chars],
            timed_out,
        )


def _execute(
    data: CodeRequest, directory: Path, gcc: str | None,
    *, timeout_seconds: float, max_output_chars: int,
) -> CodeResult:
    source = directory / ("lesson.c" if gcc else "lesson.py")
    source.write_text(data.code, encoding="utf-8")
    executable = directory / ("lesson.exe" if os.name == "nt" else "lesson")
    command = [sys.executable, "-I", "-S", "-u", "-X", "utf8", str(source)]
    if gcc:
        exit_code, stdout, stderr, timeout = _run(
            [gcc, "-std=c11", "-O0", "-Wall", "-Werror=format",
             "-Werror=implicit-function-declaration",
             str(source), "-o", str(executable)], directory,
            timeout_seconds=timeout_seconds, max_output_chars=max_output_chars,
        )
        if timeout or exit_code:
            return CodeResult(
                exit_code=exit_code, stdout=stdout, stderr=stderr,
                status="timeout" if timeout else "compile_error",
                summary="编译超时" if timeout else "编译失败",
            )
        command = [str(executable)]
    exit_code, stdout, stderr, timeout = _run(
        command, directory,
        timeout_seconds=timeout_seconds, max_output_chars=max_output_chars,
    )
    status, summary = "verified", "代码运行成功"
    if timeout:
        status, summary = "timeout", "代码运行超时"
    elif exit_code:
        status, summary = "runtime_error", "代码运行失败"
    elif data.expected_stdout is not None and stdout != data.expected_stdout.replace("\r\n", "\n"):
        status, summary = "output_mismatch", "实际输出与预期不符"
    return CodeResult(
        compiled=True, exit_code=exit_code, stdout=stdout, stderr=stderr,
        status=status, summary=summary,
    )


def verify_code(data: CodeRequest) -> CodeResult:
    """检查课堂代码的语法范围并限时运行。"""
    settings = get_settings()
    if not settings.enable_code_sandbox:
        return CodeResult(status="tool_unavailable", summary="代码沙箱已关闭")
    gcc = shutil.which(settings.c_compiler_bin) if data.language == "c" else None
    if data.language == "c" and gcc is None:
        return CodeResult(
            status="tool_unavailable", summary=f"本机未找到编译器 {settings.c_compiler_bin}",
        )
    if not _allowed(data):
        return CodeResult(status="rejected", summary="代码超出允许执行的课堂语法范围")
    try:
        with TemporaryDirectory() as directory:
            return _execute(
                data, Path(directory).resolve(), gcc,
                timeout_seconds=settings.code_sandbox_timeout_seconds,
                max_output_chars=settings.code_sandbox_max_output_chars,
            )
    except OSError:
        return CodeResult(status="runner_error", summary="无法启动或清理代码运行器")
