"""Volcano-style physical operators.

Each operator publishes its output columns and a binding, then yields rows
one tuple at a time from `execute()`. Blocking operators (sort, hash join
build side, aggregation) buffer only what they must; everything else streams,
so `SELECT ... LIMIT 5` over a large table stops reading almost immediately.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from . import ast
from .catalog import Table
from .errors import PlanError
from .expr import Binding, Compiled, compile_expr

Row = tuple


def scan_binding(alias: str, names: tuple[str, ...], offset: int = 0) -> Binding:
    """Expose each column both qualified ("u.id") and bare ("id")."""
    binding: Binding = {}
    for i, name in enumerate(names):
        binding[f"{alias}.{name}"] = offset + i
        binding.setdefault(name, offset + i)
    return binding


class Operator:
    name = "Operator"
    columns: list[str] = []
    binding: Binding = {}
    children: list[Operator] = []

    def detail(self) -> str:
        return ""

    def execute(self) -> Iterator[Row]:  # pragma: no cover - abstract
        raise NotImplementedError

    def explain(self, depth: int = 0) -> list[str]:
        pad = "  " * depth
        detail = self.detail()
        head = f"{pad}{self.name}" + (f"({detail})" if detail else "")
        out = [head]
        for child in self.children:
            out += child.explain(depth + 1)
        return out


class SingleRow(Operator):
    """One empty row, so `SELECT 1` has something to project from."""

    name = "SingleRow"

    def __init__(self) -> None:
        self.columns = []
        self.binding = {}
        self.children = []

    def execute(self) -> Iterator[Row]:
        yield ()


class SeqScan(Operator):
    name = "SeqScan"

    def __init__(self, table: Table, alias: str, predicate: ast.Expr | None = None) -> None:
        self.table = table
        self.alias = alias
        self.columns = [f"{alias}.{c}" for c in table.schema.names]
        self.binding = scan_binding(alias, table.schema.names)
        self.children = []
        self.predicate_expr = predicate
        self._predicate: Compiled | None = (
            compile_expr(predicate, self.binding) if predicate is not None else None
        )

    def detail(self) -> str:
        same = self.alias == self.table.name
        label = self.table.name if same else f"{self.table.name} AS {self.alias}"
        if self.predicate_expr is not None:
            return f"{label}, filter={self.predicate_expr}"
        return label

    def execute(self) -> Iterator[Row]:
        for _, row in self.table.scan():
            if self._predicate is None or self._predicate(row) is True:
                yield row


class IndexScan(Operator):
    """Walk a B+ tree over a key range, then fetch each row by RID."""

    name = "IndexScan"

    def __init__(
        self,
        table: Table,
        alias: str,
        index_name: str,
        low: Any = None,
        high: Any = None,
        include_low: bool = True,
        include_high: bool = True,
        predicate: ast.Expr | None = None,
    ) -> None:
        self.table = table
        self.alias = alias
        self.index_name = index_name
        self.defn, self.tree = table.indexes[index_name]
        self.low, self.high = low, high
        self.include_low, self.include_high = include_low, include_high
        self.columns = [f"{alias}.{c}" for c in table.schema.names]
        self.binding = scan_binding(alias, table.schema.names)
        self.children = []
        self.predicate_expr = predicate
        self._predicate: Compiled | None = (
            compile_expr(predicate, self.binding) if predicate is not None else None
        )

    def detail(self) -> str:
        col = self.defn.column
        exact = self.low is not None and self.low == self.high
        if exact and self.include_low and self.include_high:
            cond = f"{col} = {self.low!r}"
        else:
            parts = []
            if self.low is not None:
                parts.append(f"{col} {'>=' if self.include_low else '>'} {self.low!r}")
            if self.high is not None:
                parts.append(f"{col} {'<=' if self.include_high else '<'} {self.high!r}")
            cond = " AND ".join(parts) or "full index"
        text = f"{self.table.name} using {self.index_name}, {cond}"
        if self.predicate_expr is not None:
            text += f", filter={self.predicate_expr}"
        return text

    def execute(self) -> Iterator[Row]:
        for rid in self.tree.range(self.low, self.high, self.include_low, self.include_high):
            row = self.table.get(rid)
            if row is None:  # the row was deleted but the index entry lingered
                continue
            if self._predicate is None or self._predicate(row) is True:
                yield row


class Filter(Operator):
    name = "Filter"

    def __init__(self, child: Operator, predicate: ast.Expr) -> None:
        self.child = child
        self.children = [child]
        self.columns = child.columns
        self.binding = child.binding
        self.predicate_expr = predicate
        self._predicate = compile_expr(predicate, child.binding)

    def detail(self) -> str:
        return str(self.predicate_expr)

    def execute(self) -> Iterator[Row]:
        for row in self.child.execute():
            if self._predicate(row) is True:
                yield row


def _merge_bindings(left: Operator, right: Operator) -> Binding:
    binding = dict(left.binding)
    offset = len(left.columns)
    ambiguous = set()
    for key, idx in right.binding.items():
        if "." in key:
            binding[key] = idx + offset
        elif key in binding:
            ambiguous.add(key)  # bare name now means two things; force qualification
        else:
            binding[key] = idx + offset
    for key in ambiguous:
        binding.pop(key, None)
    return binding


class NestedLoopJoin(Operator):
    name = "NestedLoopJoin"

    def __init__(self, left: Operator, right: Operator, predicate: ast.Expr) -> None:
        self.left, self.right = left, right
        self.children = [left, right]
        self.columns = left.columns + right.columns
        self.binding = _merge_bindings(left, right)
        self.predicate_expr = predicate
        self._predicate = compile_expr(predicate, self.binding)

    def detail(self) -> str:
        return str(self.predicate_expr)

    def execute(self) -> Iterator[Row]:
        inner = list(self.right.execute())
        for outer_row in self.left.execute():
            for inner_row in inner:
                combined = outer_row + inner_row
                if self._predicate(combined) is True:
                    yield combined


class HashJoin(Operator):
    """Equi-join: build a hash table on the right input, probe with the left."""

    name = "HashJoin"

    def __init__(
        self,
        left: Operator,
        right: Operator,
        left_key: ast.Expr,
        right_key: ast.Expr,
        residual: ast.Expr | None = None,
    ) -> None:
        self.left, self.right = left, right
        self.children = [left, right]
        self.columns = left.columns + right.columns
        self.binding = _merge_bindings(left, right)
        self.left_key_expr, self.right_key_expr = left_key, right_key
        self._left_key = compile_expr(left_key, left.binding)
        self._right_key = compile_expr(right_key, right.binding)
        self.residual_expr = residual
        self._residual = compile_expr(residual, self.binding) if residual is not None else None

    def detail(self) -> str:
        text = f"{self.left_key_expr} = {self.right_key_expr}"
        if self.residual_expr is not None:
            text += f", residual={self.residual_expr}"
        return text

    def execute(self) -> Iterator[Row]:
        buckets: dict[Any, list[Row]] = {}
        for row in self.right.execute():
            key = self._right_key(row)
            if key is None:  # NULL never matches anything in an equi-join
                continue
            buckets.setdefault(key, []).append(row)
        for outer in self.left.execute():
            key = self._left_key(outer)
            if key is None:
                continue
            for inner in buckets.get(key, ()):
                combined = outer + inner
                if self._residual is None or self._residual(combined) is True:
                    yield combined


class _Accumulator:
    """One aggregate's running state for one group."""

    __slots__ = ("func", "count", "total", "best")

    def __init__(self, func: str) -> None:
        self.func = func
        self.count = 0
        self.total: Any = 0
        self.best: Any = None

    def add(self, value: Any, counts_nulls: bool) -> None:
        if value is None and not counts_nulls:
            return
        self.count += 1
        if self.func in ("SUM", "AVG") and value is not None:
            self.total += value
        elif self.func == "MIN":
            self.best = value if self.best is None else min(self.best, value)
        elif self.func == "MAX":
            self.best = value if self.best is None else max(self.best, value)

    def value(self) -> Any:
        if self.func == "COUNT":
            return self.count
        if self.count == 0:
            return None
        if self.func == "SUM":
            return self.total
        if self.func == "AVG":
            return self.total / self.count
        return self.best


class HashAggregate(Operator):
    name = "HashAggregate"

    def __init__(
        self,
        child: Operator,
        group_exprs: list[ast.Expr],
        aggregates: list[ast.Aggregate],
        having: ast.Expr | None = None,
    ) -> None:
        self.child = child
        self.children = [child]
        self.group_exprs = group_exprs
        self.aggregates = aggregates
        self._group = [compile_expr(e, child.binding) for e in group_exprs]
        self._args = [
            compile_expr(a.arg, child.binding) if a.arg is not None else None for a in aggregates
        ]
        self.columns = [str(e) for e in group_exprs] + [str(a) for a in aggregates]
        self.binding = {name: i for i, name in enumerate(self.columns)}
        for i, expr in enumerate(group_exprs):
            if isinstance(expr, ast.ColumnRef) and expr.table:
                self.binding.setdefault(expr.name, i)
        self.having_expr = having
        self._having = compile_expr(having, self.binding) if having is not None else None

    def detail(self) -> str:
        parts = []
        if self.group_exprs:
            parts.append("group=[" + ", ".join(str(e) for e in self.group_exprs) + "]")
        parts.append("aggs=[" + ", ".join(str(a) for a in self.aggregates) + "]")
        if self.having_expr is not None:
            parts.append(f"having={self.having_expr}")
        return ", ".join(parts)

    def execute(self) -> Iterator[Row]:
        groups: dict[Row, list[_Accumulator]] = {}
        order: list[Row] = []
        for row in self.child.execute():
            key = tuple(fn(row) for fn in self._group)
            accs = groups.get(key)
            if accs is None:
                accs = [_Accumulator(a.func) for a in self.aggregates]
                groups[key] = accs
                order.append(key)
            for acc, arg in zip(accs, self._args, strict=True):
                if arg is None:  # COUNT(*)
                    acc.add(1, counts_nulls=True)
                else:
                    acc.add(arg(row), counts_nulls=False)

        if not self.group_exprs and not groups:
            # An aggregate with no GROUP BY always returns exactly one row.
            groups[()] = [_Accumulator(a.func) for a in self.aggregates]
            order.append(())

        for key in order:
            out = key + tuple(acc.value() for acc in groups[key])
            if self._having is None or self._having(out) is True:
                yield out


class Projection(Operator):
    name = "Projection"

    def __init__(self, child: Operator, items: list[tuple[ast.Expr, str]]) -> None:
        self.child = child
        self.children = [child]
        self.items = items
        self._exprs = [compile_expr(expr, child.binding) for expr, _ in items]
        self.columns = [name for _, name in items]
        self.binding = {name: i for i, name in enumerate(self.columns)}

    def detail(self) -> str:
        return ", ".join(self.columns)

    def execute(self) -> Iterator[Row]:
        for row in self.child.execute():
            yield tuple(fn(row) for fn in self._exprs)


class Sort(Operator):
    name = "Sort"

    def __init__(self, child: Operator, keys: list[tuple[ast.Expr, bool]]) -> None:
        self.child = child
        self.children = [child]
        self.keys = keys
        self._keys = [(compile_expr(e, child.binding), asc) for e, asc in keys]
        self.columns = child.columns
        self.binding = child.binding

    def detail(self) -> str:
        return ", ".join(f"{e} {'ASC' if asc else 'DESC'}" for e, asc in self.keys)

    def execute(self) -> Iterator[Row]:
        rows = list(self.child.execute())
        # Sort each key separately, least significant first, so mixed
        # ASC/DESC works without inventing a reversed comparator.
        for fn, ascending in reversed(self._keys):
            try:
                rows.sort(key=lambda r, fn=fn: _sort_key(fn(r)), reverse=not ascending)
            except TypeError as exc:  # pragma: no cover - defensive
                raise PlanError("cannot ORDER BY values of mixed types") from exc
        yield from rows


def _sort_key(value: Any) -> tuple[int, Any]:
    """NULLs sort first, and types never get compared against each other."""
    if value is None:
        return (0, 0)
    if isinstance(value, bool):
        return (1, int(value))
    if isinstance(value, (int, float)):
        return (1, value)
    return (2, value)


class Limit(Operator):
    name = "Limit"

    def __init__(self, child: Operator, count: int) -> None:
        self.child = child
        self.children = [child]
        self.count = count
        self.columns = child.columns
        self.binding = child.binding

    def detail(self) -> str:
        return str(self.count)

    def execute(self) -> Iterator[Row]:
        if self.count <= 0:
            return
        for i, row in enumerate(self.child.execute()):
            yield row
            if i + 1 >= self.count:
                return
