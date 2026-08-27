"""Turn a parsed SELECT into a tree of physical operators.

Three optimisations happen here, and EXPLAIN shows all of them:

1. **Predicate pushdown** — the WHERE clause is split on AND and each part
   is attached to the lowest relation that can evaluate it, so rows are
   discarded before they reach a join.
2. **Index selection** — a pushed-down predicate of the form `col = 3` or
   `col > 3` on an indexed column becomes a bounded IndexScan instead of a
   SeqScan, and the predicate is then dropped rather than re-checked.
3. **Join method choice** — an ON clause that is a top-level equality with
   one side per relation becomes a HashJoin; anything else falls back to a
   NestedLoopJoin.
"""

from __future__ import annotations

from typing import Any

from . import ast
from .catalog import Catalog, Table
from .errors import PlanError, StorageError
from .executor import (
    Filter,
    HashAggregate,
    HashJoin,
    IndexScan,
    Limit,
    NestedLoopJoin,
    Operator,
    Projection,
    SeqScan,
    SingleRow,
    Sort,
)
from .expr import combine, conjuncts, contains_aggregate, substitute
from .record import coerce

RANGE_OPS = {"<", "<=", ">", ">="}


def collect_aggregates(node: ast.Expr | None, out: list[ast.Aggregate]) -> None:
    if node is None:
        return
    if isinstance(node, ast.Aggregate):
        if not any(str(node) == str(a) for a in out):
            out.append(node)
        return
    if isinstance(node, ast.BinaryOp):
        collect_aggregates(node.left, out)
        collect_aggregates(node.right, out)
    elif isinstance(node, ast.UnaryOp):
        collect_aggregates(node.operand, out)
    elif isinstance(node, ast.IsNull):
        collect_aggregates(node.operand, out)


class Planner:
    def __init__(self, catalog: Catalog) -> None:
        self.catalog = catalog

    # ------------------------------------------------------------------ public

    def plan(self, select: ast.Select) -> Operator:
        if select.from_ is None:
            if select.where or select.joins or select.group_by:
                raise PlanError("a query without FROM cannot have WHERE, JOIN or GROUP BY")
            return self._project(SingleRow(), select, {})

        refs = [select.from_] + [j.table for j in select.joins]
        columns_by_alias = {
            ref.key: self.catalog.get(ref.name).schema.names for ref in refs
        }
        where_parts = conjuncts(select.where)

        # 1. base relation, with every WHERE conjunct that mentions only it
        first = select.from_
        mine, where_parts = self._split_for(where_parts, first.key, columns_by_alias)
        root: Operator = self._scan(first, mine, columns_by_alias)

        # 2. joins, left-deep in the order they were written
        for join in select.joins:
            on_parts = conjuncts(join.on)
            right_only, on_parts = self._split_for(on_parts, join.table.key, columns_by_alias)
            pushed, where_parts = self._split_for(where_parts, join.table.key, columns_by_alias)
            right = self._scan(join.table, right_only + pushed, columns_by_alias)
            root = self._join(root, right, on_parts, columns_by_alias)

        # 3. whatever is left of WHERE spans relations, so it sits above the join
        residual = combine(where_parts)
        if residual is not None:
            root = Filter(root, residual)

        # 4. grouping and aggregation
        aggregates: list[ast.Aggregate] = []
        for item in select.items:
            if item.expr is not None:
                collect_aggregates(item.expr, aggregates)
        collect_aggregates(select.having, aggregates)
        for expr, _ in select.order_by:
            collect_aggregates(expr, aggregates)
        if aggregates or select.group_by:
            if select.having is not None and not contains_aggregate(select.having):
                pass  # a HAVING without aggregates is legal, just unusual
            root = HashAggregate(root, select.group_by, aggregates, select.having)
        elif select.having is not None:
            raise PlanError("HAVING requires GROUP BY or an aggregate")

        # 5. ORDER BY runs before projection so it can see input columns,
        #    with output aliases substituted back to the expressions they name.
        aliases = {
            item.alias: item.expr
            for item in select.items
            if item.alias and item.expr is not None
        }
        if select.order_by:
            keys = [(substitute(expr, aliases), asc) for expr, asc in select.order_by]
            root = Sort(root, keys)

        root = self._project(root, select, columns_by_alias)
        if select.limit is not None:
            root = Limit(root, select.limit)
        return root

    # ----------------------------------------------------------------- helpers

    def _relations_of(
        self, node: ast.Expr, columns_by_alias: dict[str, tuple[str, ...]]
    ) -> set[str]:
        """Relations an expression depends on, resolving bare column names."""
        if isinstance(node, ast.ColumnRef):
            if node.table:
                return {node.table}
            owners = {a for a, cols in columns_by_alias.items() if node.name in cols}
            if len(owners) == 1:
                return owners
            if not owners:
                raise PlanError(f"unknown column {node.name!r}")
            return owners  # ambiguous: never pushed down, resolved later or rejected
        if isinstance(node, ast.BinaryOp):
            return self._relations_of(node.left, columns_by_alias) | self._relations_of(
                node.right, columns_by_alias
            )
        if isinstance(node, ast.UnaryOp):
            return self._relations_of(node.operand, columns_by_alias)
        if isinstance(node, ast.IsNull):
            return self._relations_of(node.operand, columns_by_alias)
        if isinstance(node, ast.Aggregate):
            return set() if node.arg is None else self._relations_of(node.arg, columns_by_alias)
        return set()

    def _split_for(
        self,
        parts: list[ast.Expr],
        alias: str,
        columns_by_alias: dict[str, tuple[str, ...]],
    ) -> tuple[list[ast.Expr], list[ast.Expr]]:
        """Partition conjuncts into (evaluable on `alias` alone, everything else)."""
        mine, rest = [], []
        for part in parts:
            if contains_aggregate(part):
                rest.append(part)
                continue
            rels = self._relations_of(part, columns_by_alias)
            (mine if rels == {alias} else rest).append(part)
        return mine, rest

    def _scan(
        self,
        ref: ast.TableRef,
        parts: list[ast.Expr],
        columns_by_alias: dict[str, tuple[str, ...]],
    ) -> Operator:
        table = self.catalog.get(ref.name)
        choice = self._choose_index(table, ref.key, parts)
        if choice is None:
            return SeqScan(table, ref.key, combine(parts))
        index_name, bounds, consumed = choice
        leftover = [p for i, p in enumerate(parts) if i not in consumed]
        return IndexScan(
            table,
            ref.key,
            index_name,
            low=bounds["low"],
            high=bounds["high"],
            include_low=bounds["include_low"],
            include_high=bounds["include_high"],
            predicate=combine(leftover),
        )

    def _choose_index(
        self, table: Table, alias: str, parts: list[ast.Expr]
    ) -> tuple[str, dict[str, Any], set[int]] | None:
        """Pick the index whose column has the most selective usable predicate.

        Rows whose indexed column is NULL are absent from the index, which is
        safe here: `=` and every range operator are false for NULL anyway.
        """
        best: tuple[str, dict[str, Any], set[int]] | None = None
        best_rank = 0
        for defn, _tree in table.indexes.values():
            bounds: dict[str, Any] = {
                "low": None,
                "high": None,
                "include_low": True,
                "include_high": True,
            }
            consumed: set[int] = set()
            rank = 0
            for i, part in enumerate(parts):
                match = self._as_column_predicate(part, alias, defn.column, table)
                if match is None:
                    continue
                op, value = match
                if op == "=":
                    bounds["low"] = bounds["high"] = value
                    bounds["include_low"] = bounds["include_high"] = True
                    consumed.add(i)
                    rank = 3
                    break
                if op in (">", ">="):
                    bounds["low"] = value
                    bounds["include_low"] = op == ">="
                else:
                    bounds["high"] = value
                    bounds["include_high"] = op == "<="
                consumed.add(i)
                rank = max(rank, 2)
            if rank > best_rank:
                best_rank = rank
                best = (defn.name, bounds, consumed)
        return best

    @staticmethod
    def _as_column_predicate(
        part: ast.Expr, alias: str, column: str, table: Table
    ) -> tuple[str, Any] | None:
        """Recognise `col <op> literal` (in either order) on the indexed column."""
        if not isinstance(part, ast.BinaryOp):
            return None
        op = part.op
        if op != "=" and op not in RANGE_OPS:
            return None
        flip = {"<": ">", "<=": ">=", ">": "<", ">=": "<=", "=": "="}
        candidates = ((part.left, part.right, op), (part.right, part.left, flip[op]))
        for left, right, effective in candidates:
            if isinstance(left, ast.ColumnRef) and isinstance(right, ast.Literal):
                if left.name != column:
                    continue
                if left.table not in (None, alias):
                    continue
                if right.value is None:
                    return None
                col_type = table.schema.columns[table.schema.index_of(column)].type
                try:
                    return effective, coerce(right.value, col_type)
                except StorageError:
                    return None  # type mismatch: fall back to a sequential scan
        return None

    def _join(
        self,
        left: Operator,
        right: Operator,
        on_parts: list[ast.Expr],
        columns_by_alias: dict[str, tuple[str, ...]],
    ) -> Operator:
        if not on_parts:
            raise PlanError("JOIN requires an ON condition")
        for i, part in enumerate(on_parts):
            if not (isinstance(part, ast.BinaryOp) and part.op == "="):
                continue
            for a, b in ((part.left, part.right), (part.right, part.left)):
                if self._resolves_in(a, left) and self._resolves_in(b, right):
                    residual = combine([p for j, p in enumerate(on_parts) if j != i])
                    return HashJoin(left, right, a, b, residual)
        return NestedLoopJoin(left, right, combine(on_parts))

    @staticmethod
    def _resolves_in(node: ast.Expr, side: Operator) -> bool:
        if isinstance(node, ast.ColumnRef):
            return node.qualified in side.binding or node.name in side.binding
        return False

    def _project(
        self,
        child: Operator,
        select: ast.Select,
        columns_by_alias: dict[str, tuple[str, ...]],
    ) -> Operator:
        items: list[tuple[ast.Expr, str]] = []
        for item in select.items:
            if item.is_star:
                items += self._expand_star(item, child, columns_by_alias)
                continue
            assert item.expr is not None
            name = item.alias or (
                item.expr.name if isinstance(item.expr, ast.ColumnRef) else str(item.expr)
            )
            items.append((item.expr, name))
        if not items:
            raise PlanError("SELECT list is empty")
        return Projection(child, items)

    @staticmethod
    def _expand_star(
        item: ast.SelectItem,
        child: Operator,
        columns_by_alias: dict[str, tuple[str, ...]],
    ) -> list[tuple[ast.Expr, str]]:
        if not columns_by_alias:
            raise PlanError("* requires a FROM clause")
        seen: dict[str, int] = {}
        for cols in columns_by_alias.values():
            for col in cols:
                seen[col] = seen.get(col, 0) + 1
        out: list[tuple[ast.Expr, str]] = []
        for alias, cols in columns_by_alias.items():
            if item.star_table and alias != item.star_table:
                continue
            for col in cols:
                label = col if seen[col] == 1 else f"{alias}.{col}"
                out.append((ast.ColumnRef(col, table=alias), label))
        if not out:
            raise PlanError(f"unknown table {item.star_table!r} in select list")
        return out
