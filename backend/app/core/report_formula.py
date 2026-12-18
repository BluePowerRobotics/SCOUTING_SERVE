"""报告公式：受限语法解析 + 求值（docs/03 §14.3 `formula`，D-181）。

安全约束（保存时校验即拒绝）：
- 仅允许数字、括号、``+ - * /``、一元 ``-``、比较 ``< <= > >= == !=``、
  ``and/or/not``、``if(cond,a,b)``、``round(x,n)``、``abs(x)``、``coalesce(...)``
  以及聚合函数 ``mean/sum/min/max/median/rate/latest/first/count/count_distinct(alias)``。
- 别名只允许出现在聚合函数参数位置；未知函数/未知别名/属性访问/下标/lambda/
  赋值/import 等一律拒绝；表达式长度 ≤2000，AST 节点 ≤200，深度 ≤20。

绝不使用 ``eval`` / ``exec``：解析用 ``ast.parse`` 后由本模块逐节点求值。
运行期除零、空样本参与算术返回 ``None``（``null``）。
"""

from __future__ import annotations

import ast
import json
import math
import re
from functools import lru_cache
from typing import Any, Iterable

MAX_FORMULA_LENGTH = 2000
MAX_NODES = 200
MAX_DEPTH = 20

AGGREGATE_FUNCS = {
    "mean",
    "sum",
    "min",
    "max",
    "median",
    "rate",
    "latest",
    "first",
    "count",
    "count_distinct",
}
SCALAR_FUNCS = {"if", "round", "abs", "coalesce"}
ALL_FUNCS = AGGREGATE_FUNCS | SCALAR_FUNCS

#: ``if`` 是 Python 关键字，不能直接作为函数名解析；解析前改写成内部名 ``_if``。
_IF_ALIAS = "_if"
_IF_PATTERN = re.compile(r"\bif\s*\(")


def _prepare(source: str) -> str:
    """把契约里的 ``if(cond, a, b)`` 改写成可被 ``ast.parse`` 解析的调用。"""
    return _IF_PATTERN.sub(_IF_ALIAS + "(", source)


def _func_name(raw: str) -> str:
    return "if" if raw in ("if", _IF_ALIAS) else raw

#: 函数元数：(最少参数, 最多参数)；None 表示不限
ARITY: dict[str, tuple[int, int | None]] = {
    "if": (3, 3),
    "round": (2, 2),
    "abs": (1, 1),
    "coalesce": (1, None),
    "mean": (1, 1),
    "sum": (1, 1),
    "min": (1, 1),
    "max": (1, 1),
    "median": (1, 1),
    "rate": (1, 1),
    "latest": (1, 1),
    "first": (1, 1),
    "count": (1, 1),
    "count_distinct": (1, 1),
}

_ALLOWED_BINOPS = (ast.Add, ast.Sub, ast.Mult, ast.Div)
_ALLOWED_CMPOPS = (ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.Eq, ast.NotEq)


class FormulaError(ValueError):
    """公式非法（语法/未知函数/未知别名/非法节点/超限）。"""


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _canonical(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    except (TypeError, ValueError):
        return repr(value)


def _validate_node(node: ast.AST, aliases: set[str], errors: list[str], depth: int, counter: list[int]) -> None:
    counter[0] += 1
    if counter[0] > MAX_NODES:
        if not any("节点" in e for e in errors):
            errors.append(f"公式过于复杂：AST 节点超过 {MAX_NODES} 个")
        return
    if depth > MAX_DEPTH:
        if not any("嵌套" in e for e in errors):
            errors.append(f"公式过于复杂：嵌套深度超过 {MAX_DEPTH} 层")
        return

    if isinstance(node, ast.Expression):
        _validate_node(node.body, aliases, errors, depth + 1, counter)
        return
    if isinstance(node, ast.Constant):
        if node.value is None or isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
            return
        errors.append(f"公式只允许数字常量，发现非法常量 {node.value!r}")
        return
    if isinstance(node, ast.BinOp):
        if not isinstance(node.op, _ALLOWED_BINOPS):
            errors.append(f"公式不支持运算符 {type(node.op).__name__}")
            return
        _validate_node(node.left, aliases, errors, depth + 1, counter)
        _validate_node(node.right, aliases, errors, depth + 1, counter)
        return
    if isinstance(node, ast.UnaryOp):
        if isinstance(node.op, ast.USub):
            _validate_node(node.operand, aliases, errors, depth + 1, counter)
            return
        if isinstance(node.op, ast.Not):
            _validate_node(node.operand, aliases, errors, depth + 1, counter)
            return
        errors.append("公式只支持一元 - 与 not")
        return
    if isinstance(node, ast.BoolOp):
        if not isinstance(node.op, (ast.And, ast.Or)):
            errors.append(f"公式不支持逻辑运算 {type(node.op).__name__}")
            return
        for value in node.values:
            _validate_node(value, aliases, errors, depth + 1, counter)
        return
    if isinstance(node, ast.Compare):
        if len(node.ops) != 1 or len(node.comparators) != 1:
            errors.append("公式的比较不支持链式写法，请用 and 连接")
            return
        if not isinstance(node.ops[0], _ALLOWED_CMPOPS):
            errors.append("公式只支持比较运算 < <= > >= == !=")
            return
        _validate_node(node.left, aliases, errors, depth + 1, counter)
        _validate_node(node.comparators[0], aliases, errors, depth + 1, counter)
        return
    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name):
            errors.append("公式只支持直接调用白名单函数")
            return
        name = _func_name(node.func.id)
        if name not in ALL_FUNCS:
            errors.append(f"公式使用了未知函数 {name}")
            return
        if node.keywords:
            errors.append(f"函数 {name} 不支持关键字参数")
            return
        lo, hi = ARITY[name]
        count = len(node.args)
        if count < lo or (hi is not None and count > hi):
            errors.append(f"函数 {name} 的参数个数不合法")
            return
        if name in AGGREGATE_FUNCS:
            arg = node.args[0]
            if not isinstance(arg, ast.Name):
                errors.append(f"聚合函数 {name} 的参数必须是来源别名（sources[].id）")
                return
            if arg.id not in aliases:
                errors.append(f"公式引用了未知别名 {arg.id}")
                return
            return
        for arg in node.args:
            _validate_node(arg, aliases, errors, depth + 1, counter)
        return
    if isinstance(node, ast.Name):
        errors.append(f"别名 {node.id} 只能用在聚合函数参数位置（如 mean({node.id})）")
        return
    errors.append(f"公式包含不允许的语法：{type(node).__name__}")


@lru_cache(maxsize=256)
def _parse_cached(formula: str, aliases: tuple[str, ...]) -> ast.AST:
    if not isinstance(formula, str):
        raise FormulaError("公式必须是字符串")
    if len(formula) > MAX_FORMULA_LENGTH:
        raise FormulaError(f"公式长度不能超过 {MAX_FORMULA_LENGTH} 个字符")
    if not formula.strip():
        raise FormulaError("公式不能为空")
    try:
        tree = ast.parse(_prepare(formula), mode="eval")
    except SyntaxError as exc:
        raise FormulaError(f"公式语法错误：{exc.msg}") from None
    except (ValueError, MemoryError, RecursionError):
        raise FormulaError("公式无法解析") from None
    errors: list[str] = []
    _validate_node(tree, set(aliases), errors, 0, [0])
    if errors:
        raise FormulaError("；".join(dict.fromkeys(errors)))
    return tree


def parse_formula(formula: str, aliases: Iterable[str]) -> ast.AST:
    """解析并校验公式；非法抛 FormulaError。结果带缓存（AST 只读）。"""
    return _parse_cached(formula, tuple(dict.fromkeys(str(a) for a in aliases)))


def validate_formula(formula: Any, aliases: Iterable[str]) -> list[str]:
    """保存时校验：返回中文错误列表（空 = 通过）。"""
    if not isinstance(formula, str):
        return ["公式必须是字符串"]
    if not formula.strip():
        return ["公式不能为空"]
    try:
        parse_formula(formula, aliases)
    except FormulaError as exc:
        return [str(exc)]
    return []


# ------------------------------------------------------------------ 求值


def _truthy(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, bool):
        return value
    if _is_number(value):
        return value != 0
    if isinstance(value, str):
        return bool(value.strip())
    return bool(value)


def _numeric_list(values: Iterable[Any]) -> list[float]:
    return [float(v) for v in values if _is_number(v)]


def _aggregate(name: str, values: list[Any]) -> Any:
    if name == "count":
        return len([v for v in values if v is not None])
    if name == "count_distinct":
        return len({_canonical(v) for v in values if v is not None})
    if name == "latest":
        return values[-1] if values else None
    if name == "first":
        return values[0] if values else None
    if name == "rate":
        if not values:
            return None
        return sum(1 for v in values if _truthy(v)) / len(values)
    numbers = _numeric_list(values)
    if not numbers:
        return None
    if name == "mean":
        return sum(numbers) / len(numbers)
    if name == "sum":
        return sum(numbers)
    if name == "min":
        return min(numbers)
    if name == "max":
        return max(numbers)
    if name == "median":
        ordered = sorted(numbers)
        mid = len(ordered) // 2
        if len(ordered) % 2:
            return ordered[mid]
        return (ordered[mid - 1] + ordered[mid]) / 2
    raise FormulaError(f"未知聚合函数 {name}")


def evaluate_formula(tree: ast.AST, alias_samples: dict[str, list[Any]]) -> Any:
    """按别名样本求值；任何运行期错误（除零/类型不符）返回 None。"""
    cache: dict[tuple[str, str], Any] = {}

    def agg(name: str, alias: str) -> Any:
        key = (name, alias)
        if key not in cache:
            cache[key] = _aggregate(name, alias_samples.get(alias, []))
        return cache[key]

    def ev(node: ast.AST) -> Any:
        if isinstance(node, ast.Expression):
            return ev(node.body)
        if isinstance(node, ast.Constant):
            if node.value is None:
                return None
            if _is_number(node.value):
                return node.value
            return None
        if isinstance(node, ast.BinOp):
            left = ev(node.left)
            right = ev(node.right)
            if not _is_number(left) or not _is_number(right):
                return None
            try:
                if isinstance(node.op, ast.Add):
                    return left + right
                if isinstance(node.op, ast.Sub):
                    return left - right
                if isinstance(node.op, ast.Mult):
                    return left * right
                if isinstance(node.op, ast.Div):
                    if right == 0:
                        return None
                    return left / right
            except (ArithmeticError, TypeError, ValueError):
                return None
            return None
        if isinstance(node, ast.UnaryOp):
            value = ev(node.operand)
            if isinstance(node.op, ast.USub):
                return -value if _is_number(value) else None
            if isinstance(node.op, ast.Not):
                if value is None:
                    return None
                return not _truthy(value)
            return None
        if isinstance(node, ast.BoolOp):
            results = [ev(v) for v in node.values]
            if isinstance(node.op, ast.And):
                if any(r is False or r == 0 for r in results):
                    return False
                if any(r is None for r in results):
                    return None
                return True
            if isinstance(node.op, ast.Or):
                if any(_truthy(r) and r is not None for r in results):
                    return True
                if any(r is None for r in results):
                    return None
                return False
            return None
        if isinstance(node, ast.Compare):
            left = ev(node.left)
            right = ev(node.comparators[0])
            if left is None or right is None:
                return None
            op = node.ops[0]
            try:
                if isinstance(op, ast.Lt):
                    return left < right
                if isinstance(op, ast.LtE):
                    return left <= right
                if isinstance(op, ast.Gt):
                    return left > right
                if isinstance(op, ast.GtE):
                    return left >= right
                if isinstance(op, ast.Eq):
                    return left == right
                if isinstance(op, ast.NotEq):
                    return left != right
            except TypeError:
                return None
            return None
        if isinstance(node, ast.Call):
            name = _func_name(node.func.id)  # type: ignore[union-attr]
            if name in AGGREGATE_FUNCS:
                return agg(name, node.args[0].id)  # type: ignore[union-attr]
            args = [ev(a) for a in node.args]
            if name == "if":
                return args[1] if _truthy(args[0]) else args[2]
            if name == "round":
                x, n = args
                if not _is_number(x) or not _is_number(n):
                    return None
                try:
                    return round(float(x), int(n))
                except (ValueError, OverflowError, ArithmeticError):
                    return None
            if name == "abs":
                x = args[0]
                return abs(float(x)) if _is_number(x) else None
            if name == "coalesce":
                for a in args:
                    if a is not None:
                        return a
                return None
            return None
        return None

    try:
        return ev(tree)
    except (ArithmeticError, TypeError, ValueError, FormulaError, RecursionError):
        return None


__all__ = [
    "FormulaError",
    "MAX_FORMULA_LENGTH",
    "MAX_NODES",
    "MAX_DEPTH",
    "parse_formula",
    "validate_formula",
    "evaluate_formula",
]
