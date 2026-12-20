"""在限时子进程中验算白名单数学表达式。"""

import ast
import subprocess
import sys
from pathlib import Path
from typing import Literal

from pydantic import AliasChoices, BaseModel, Field


class MathRequest(BaseModel):
    """可验算的表达式、目标及可选边界。"""

    operation: Literal["equivalence", "derivative", "integral", "limit"] = Field(
        validation_alias=AliasChoices("operation", "check_type"),
    )
    expression: str = Field(validation_alias=AliasChoices("expression", "lhs"))
    expected: str = Field(validation_alias=AliasChoices("expected", "rhs"))
    variable: Literal["x", "t", "u", "y", "n", "a", "b"] = "x"
    lower: str | None = None
    upper: str | None = None
    point: str = "0"
    direction: Literal["+", "-", "+-"] = "+-"


class MathResult(BaseModel):
    """确定性验算结果。"""

    verified: bool = False
    status: Literal["verified", "corrected", "warning"] = "warning"
    summary: str
    expected: str
    actual: str | None = None


def _parse(source: str, names: dict, functions: dict) -> object:
    import re

    from sympy import Float, Integer
    from sympy.parsing.sympy_parser import parse_expr

    source = source.strip()
    if len(source) > 256 or not re.fullmatch(r"[A-Za-z0-9.,+*/() \t-]+", source):
        raise ValueError("表达式包含不支持的字符或过长")
    tree = ast.parse(source, mode="eval")
    nodes = list(ast.walk(tree))
    if len(nodes) > 80:
        raise ValueError("表达式过于复杂")
    allowed = (
        ast.Expression, ast.BinOp, ast.UnaryOp, ast.Name, ast.Load, ast.Call,
        ast.Constant, ast.Add, ast.Sub, ast.Mult, ast.Div, ast.Pow, ast.UAdd, ast.USub,
    )
    for node in nodes:
        if not isinstance(node, allowed):
            raise ValueError("表达式包含不支持的语法")
        if isinstance(node, ast.Name) and node.id not in names and node.id not in functions:
            raise ValueError("表达式包含不支持的名称")
        if isinstance(node, ast.Constant) and (
            type(node.value) not in (int, float) or abs(node.value) > 10**12
        ):
            raise ValueError("常量超出允许范围")
        if isinstance(node, ast.Call) and (
            not isinstance(node.func, ast.Name) or node.func.id not in functions
        ):
            raise ValueError("表达式包含不支持的调用")
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Pow):
            exponent = node.right
            if isinstance(exponent, ast.UnaryOp) and isinstance(exponent.op, ast.USub):
                exponent = exponent.operand
            if not (
                isinstance(exponent, ast.Constant) and abs(exponent.value) <= 64
                or isinstance(exponent, ast.Name) and exponent.id in names
            ):
                raise ValueError("幂指数超出允许范围")
    locals_ = {**names, **functions, "Integer": Integer, "Float": Float}
    result = parse_expr(source, local_dict=locals_, global_dict={})
    from sympy import Expr

    if not isinstance(result, Expr):
        raise ValueError("需要一个标量数学表达式")
    return result


def _calculate(data: MathRequest) -> MathResult:
    import sympy as sp

    symbols = {name: sp.Symbol(name, real=True) for name in "x t u y n a b".split()}
    names = {**symbols, "pi": sp.pi, "E": sp.E, "oo": sp.oo}
    functions = {
        name: getattr(sp, name)
        for name in "sin cos tan sqrt exp log Abs Rational simplify".split()
    }
    functions["ln"] = sp.log

    def parse(source: str) -> object:
        return _parse(source, names, functions)

    expected = parse(data.expected)
    actual = parse(data.expression)
    variable = symbols[data.variable]
    indefinite = False
    if data.operation == "derivative":
        actual = sp.diff(actual, variable)
    elif data.operation == "integral":
        if data.lower is None and data.upper is None:
            actual = sp.integrate(actual, variable)
            indefinite = True
        elif data.lower is None or data.upper is None:
            raise ValueError("定积分必须同时指定上下限")
        else:
            actual = sp.integrate(actual, (variable, parse(data.lower), parse(data.upper)))
    elif data.operation == "limit":
        actual = sp.limit(actual, variable, parse(data.point), dir=data.direction)
    invalid = any(value.has(sp.nan, sp.zoo, sp.Integral, sp.Limit) for value in (actual, expected))
    verified = False
    if not invalid:
        if actual == expected:
            verified = True
        elif not (actual.has(sp.oo, -sp.oo) or expected.has(sp.oo, -sp.oo)):
            difference = actual - expected
            if indefinite:
                difference = sp.diff(difference, variable)
            verified = sp.simplify(difference) == 0
    return MathResult(
        verified=verified, status="verified" if verified else "warning",
        expected=data.expected, actual=str(actual),
        summary="SymPy 验算通过" if verified else "结果不符或无法确定",
    )


def verify_math(data: MathRequest) -> MathResult:
    """在独立进程验算，并将非法表达式或超时转换为警告。"""
    try:
        process = subprocess.run(
            [sys.executable, "-I", str(Path(__file__).resolve())],
            input=data.model_dump_json(), capture_output=True, text=True,
            encoding="utf-8", timeout=6, check=True,
        )
        return MathResult.model_validate_json(process.stdout)
    except subprocess.TimeoutExpired:
        return MathResult(expected=data.expected, summary="数学校验超时")
    except (ValueError, OSError, subprocess.CalledProcessError):
        return MathResult(expected=data.expected, summary="表达式无效或无法验算")


if __name__ == "__main__":
    request = MathRequest.model_validate_json(sys.stdin.buffer.read())
    try:
        result = _calculate(request)
    except (ValueError, SyntaxError, TypeError, ArithmeticError, RecursionError, AttributeError):
        result = MathResult(expected=request.expected, summary="表达式无效或无法验算")
    sys.stdout.buffer.write(result.model_dump_json().encode("utf-8"))
