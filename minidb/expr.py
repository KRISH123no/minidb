"""Compile AST expressions into closures over a positional row binding.

Every operator publishes a *binding*: a map from the printed form of an
expression ("u.id", "id", "COUNT(*)") to the column index that holds it. An
expression is compiled once at plan time; at run time it is a plain call, so
no AST walking happens per row.

NULL follows SQL's three-valued logic: comparisons against NULL are unknown,
AND/OR propagate unknown, and a WHERE clause keeps a row only when its
predicate is exactly True.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from . import ast
from .errors import PlanError

Row = tuple
Compiled = Callable[[Row], Any]

Binding = dict[str, int]


def _cmp(op: str, a: Any, b: Any) -> Any:
    if a is None or b is None:
        return None
    if op == "=":
        return a == b
    if op == "!=":
        return a != b
    try:
        if op == "<":
            return a < b
        if op == "<=":
            return a <= b
        if op == ">":
            return a > b
        return a >= b
    except TypeError as exc:
        raise PlanError(f"cannot compare {a!r} with {b!r}") from exc


def _arith(op: str, a: Any, b: Any) -> Any:
    if a is None or b is None:
        return None
    if op == "+":
        return a + b
    if op == "-":
        return a - b
    if op == "*":
        return a * b
    if b == 0:
        return None  # division by zero yields NULL rather than raising
    return a / b if op == "/" else a % b


def _and(a: Any, b: Any) -> Any:
    if a is False or b is False:
        return False
    if a is None or b is None:
        return None
    return True


def _or(a: Any, b: Any) -> Any:
    if a is True or b is True:
        return True
    if a is None or b is None:
        return None
    return False


def compile_expr(node: ast.Expr, binding: Binding) -> Compiled:
    """Turn an expression into a `row -> value` callable."""
    key = str(node)
    if key in binding:
        idx = binding[key]
        return lambda row: row[idx]

    if isinstance(node, ast.Literal):
        value = node.value
        return lambda row: value

    if isinstance(node, ast.ColumnRef):
        for candidate in (node.qualified, node.name):
            if candidate in binding:
                idx = binding[candidate]
                return lambda row: row[idx]
        raise PlanError(f"unknown column {node.qualified!r}")

    if isinstance(node, ast.UnaryOp):
        operand = compile_expr(node.operand, binding)
        if node.op == "NOT":
            return lambda row: None if (v := operand(row)) is None else not v
        return lambda row: None if (v := operand(row)) is None else -v

    if isinstance(node, ast.IsNull):
        operand = compile_expr(node.operand, binding)
        negated = node.negated
        return lambda row: (operand(row) is not None) if negated else (operand(row) is None)

    if isinstance(node, ast.BinaryOp):
        left = compile_expr(node.left, binding)
        right = compile_expr(node.right, binding)
        op = node.op
        if op == "AND":
            return lambda row: _and(left(row), right(row))
        if op == "OR":
            return lambda row: _or(left(row), right(row))
        if op in ("=", "!=", "<", "<=", ">", ">="):
            return lambda row: _cmp(op, left(row), right(row))
        return lambda row: _arith(op, left(row), right(row))

    if isinstance(node, ast.Aggregate):
        raise PlanError(f"{node} is not valid here; aggregates need GROUP BY handling")

    raise PlanError(f"cannot compile {node!r}")


def conjuncts(node: ast.Expr | None) -> list[ast.Expr]:
    """Flatten `a AND b AND c` into [a, b, c] so parts can be pushed down."""
    if node is None:
        return []
    if isinstance(node, ast.BinaryOp) and node.op == "AND":
        return conjuncts(node.left) + conjuncts(node.right)
    return [node]


def combine(parts: list[ast.Expr]) -> ast.Expr | None:
    if not parts:
        return None
    out = parts[0]
    for part in parts[1:]:
        out = ast.BinaryOp("AND", out, part)
    return out


def referenced_tables(node: ast.Expr, default: str | None = None) -> set[str]:
    """Which relations an expression touches, used to decide pushdown."""
    if isinstance(node, ast.ColumnRef):
        return {node.table} if node.table else ({default} if default else set())
    if isinstance(node, ast.BinaryOp):
        return referenced_tables(node.left, default) | referenced_tables(node.right, default)
    if isinstance(node, ast.UnaryOp):
        return referenced_tables(node.operand, default)
    if isinstance(node, ast.IsNull):
        return referenced_tables(node.operand, default)
    if isinstance(node, ast.Aggregate) and node.arg is not None:
        return referenced_tables(node.arg, default)
    return set()


def contains_aggregate(node: ast.Expr | None) -> bool:
    if node is None:
        return False
    if isinstance(node, ast.Aggregate):
        return True
    if isinstance(node, ast.BinaryOp):
        return contains_aggregate(node.left) or contains_aggregate(node.right)
    if isinstance(node, ast.UnaryOp):
        return contains_aggregate(node.operand)
    if isinstance(node, ast.IsNull):
        return contains_aggregate(node.operand)
    return False


def substitute(node: ast.Expr, aliases: dict[str, ast.Expr]) -> ast.Expr:
    """Replace bare column references that are really output aliases."""
    if isinstance(node, ast.ColumnRef) and node.table is None and node.name in aliases:
        return aliases[node.name]
    if isinstance(node, ast.BinaryOp):
        left, right = substitute(node.left, aliases), substitute(node.right, aliases)
        return ast.BinaryOp(node.op, left, right)
    if isinstance(node, ast.UnaryOp):
        return ast.UnaryOp(node.op, substitute(node.operand, aliases))
    if isinstance(node, ast.IsNull):
        return ast.IsNull(substitute(node.operand, aliases), node.negated)
    return node
