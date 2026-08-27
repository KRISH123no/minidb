"""The public entry point: `Database.execute(sql)`."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

from . import ast
from .catalog import Catalog
from .errors import CatalogError, PlanError
from .executor import Operator, scan_binding
from .expr import compile_expr
from .parser import parse
from .planner import Planner
from .record import Row, coerce


@dataclass
class Result:
    """Either a row set (SELECT/EXPLAIN) or a count plus a message (DDL/DML)."""

    columns: list[str] = field(default_factory=list)
    rows: list[Row] = field(default_factory=list)
    message: str = ""
    row_count: int = 0

    def __iter__(self) -> Iterator[Row]:
        return iter(self.rows)

    def __len__(self) -> int:
        return len(self.rows)

    def dicts(self) -> list[dict[str, Any]]:
        return [dict(zip(self.columns, row, strict=True)) for row in self.rows]


class Database:
    """A database is one directory holding a catalog, heap files and indexes."""

    def __init__(self, directory: str = ":memory:") -> None:
        self._temp = directory == ":memory:"
        if self._temp:
            import tempfile

            self._tempdir = tempfile.TemporaryDirectory(prefix="minidb-")
            directory = self._tempdir.name
        self.directory = directory
        self.catalog = Catalog(directory)
        self.planner = Planner(self.catalog)

    # ----------------------------------------------------------------- execute

    def execute(self, sql: str) -> Result:
        return self._run(parse(sql))

    def executemany(self, script: str) -> list[Result]:
        """Run every `;`-separated statement in `script`."""
        out = []
        for chunk in _split_statements(script):
            out.append(self.execute(chunk))
        return out

    def _run(self, stmt: ast.Statement) -> Result:
        if isinstance(stmt, ast.Explain):
            return self._explain(stmt.statement)
        if isinstance(stmt, ast.Select):
            plan = self.planner.plan(stmt)
            rows = list(plan.execute())
            return Result(columns=list(plan.columns), rows=rows, row_count=len(rows))
        if isinstance(stmt, ast.CreateTable):
            return self._create_table(stmt)
        if isinstance(stmt, ast.DropTable):
            return self._drop_table(stmt)
        if isinstance(stmt, ast.CreateIndex):
            return self._create_index(stmt)
        if isinstance(stmt, ast.Insert):
            return self._insert(stmt)
        if isinstance(stmt, ast.Delete):
            return self._delete(stmt)
        if isinstance(stmt, ast.Update):
            return self._update(stmt)
        raise PlanError(f"cannot execute {type(stmt).__name__}")

    def _explain(self, stmt: ast.Statement) -> Result:
        if not isinstance(stmt, ast.Select):
            raise PlanError("EXPLAIN currently supports SELECT only")
        plan = self.planner.plan(stmt)
        lines = [(line,) for line in plan.explain()]
        return Result(columns=["plan"], rows=lines, row_count=len(lines))

    # --------------------------------------------------------------------- DDL

    def _create_table(self, stmt: ast.CreateTable) -> Result:
        if stmt.if_not_exists and self.catalog.has_table(stmt.name):
            return Result(message=f"table {stmt.name} already exists")
        self.catalog.create_table(stmt.name, stmt.columns)
        return Result(message=f"created table {stmt.name}")

    def _drop_table(self, stmt: ast.DropTable) -> Result:
        if stmt.if_exists and not self.catalog.has_table(stmt.name):
            return Result(message=f"no table {stmt.name}")
        self.catalog.drop_table(stmt.name)
        return Result(message=f"dropped table {stmt.name}")

    def _create_index(self, stmt: ast.CreateIndex) -> Result:
        table = self.catalog.get(stmt.table)
        if stmt.if_not_exists and stmt.name in table.indexes:
            return Result(message=f"index {stmt.name} already exists")
        indexed = self.catalog.create_index(stmt.name, stmt.table, stmt.column)
        return Result(
            message=f"created index {stmt.name} on {stmt.table}({stmt.column}), "
            f"{indexed} row(s) indexed",
            row_count=indexed,
        )

    # --------------------------------------------------------------------- DML

    def _insert(self, stmt: ast.Insert) -> Result:
        table = self.catalog.get(stmt.table)
        names = table.schema.names
        targets = stmt.columns or list(names)
        for col in targets:
            if col not in names:
                raise CatalogError(f"no column {col!r} on {stmt.table}")
        positions = [names.index(col) for col in targets]
        empty_binding: dict[str, int] = {}
        count = 0
        for values in stmt.rows:
            if len(values) != len(targets):
                raise PlanError(
                    f"got {len(values)} values for {len(targets)} columns"
                )
            row: list[Any] = [None] * len(names)
            for pos, expr in zip(positions, values, strict=True):
                value = compile_expr(expr, empty_binding)(())
                row[pos] = coerce(value, table.schema.columns[pos].type)
            table.insert(tuple(row))
            count += 1
        table.flush()
        return Result(message=f"inserted {count} row(s)", row_count=count)

    def _delete(self, stmt: ast.Delete) -> Result:
        table = self.catalog.get(stmt.table)
        binding = scan_binding(stmt.table, table.schema.names)
        predicate = compile_expr(stmt.where, binding) if stmt.where else None
        doomed = [rid for rid, row in table.scan() if predicate is None or predicate(row) is True]
        for rid in doomed:
            table.delete(rid)
        table.flush()
        return Result(message=f"deleted {len(doomed)} row(s)", row_count=len(doomed))

    def _update(self, stmt: ast.Update) -> Result:
        table = self.catalog.get(stmt.table)
        names = table.schema.names
        binding = scan_binding(stmt.table, names)
        predicate = compile_expr(stmt.where, binding) if stmt.where else None
        setters = []
        for column, expr in stmt.assignments:
            if column not in names:
                raise CatalogError(f"no column {column!r} on {stmt.table}")
            setters.append((names.index(column), compile_expr(expr, binding)))
        targets = [
            (rid, row) for rid, row in table.scan() if predicate is None or predicate(row) is True
        ]
        for rid, row in targets:
            new_row = list(row)
            for pos, fn in setters:
                new_row[pos] = coerce(fn(row), table.schema.columns[pos].type)
            table.update(rid, tuple(new_row))
        table.flush()
        return Result(message=f"updated {len(targets)} row(s)", row_count=len(targets))

    # ------------------------------------------------------------------- admin

    def tables(self) -> list[str]:
        return self.catalog.table_names

    def plan_for(self, sql: str) -> Operator:
        """Expose the physical plan for a SELECT, for tests and EXPLAIN."""
        stmt = parse(sql)
        if isinstance(stmt, ast.Explain):
            stmt = stmt.statement
        if not isinstance(stmt, ast.Select):
            raise PlanError("plan_for expects a SELECT")
        return self.planner.plan(stmt)

    def flush(self) -> None:
        self.catalog.flush()

    def close(self) -> None:
        self.catalog.close()
        if self._temp:
            self._tempdir.cleanup()

    def __enter__(self) -> Database:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


def _split_statements(script: str) -> list[str]:
    """Split on semicolons that are not inside a string literal."""
    out, buf, in_string = [], [], False
    i = 0
    while i < len(script):
        ch = script[i]
        if in_string:
            if ch == "'":
                if i + 1 < len(script) and script[i + 1] == "'":
                    buf.append("''")
                    i += 2
                    continue
                in_string = False
            buf.append(ch)
        elif ch == "'":
            in_string = True
            buf.append(ch)
        elif ch == ";":
            chunk = "".join(buf).strip()
            if chunk:
                out.append(chunk)
            buf = []
        else:
            buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        out.append(tail)
    return out


__all__ = ["Database", "Result"]
