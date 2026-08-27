"""Abstract syntax tree produced by the parser and consumed by the planner."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .record import Column

# --------------------------------------------------------------- expressions


class Expr:
    """Base class for everything that evaluates to a value."""


@dataclass(frozen=True)
class Literal(Expr):
    value: Any

    def __str__(self) -> str:
        return "NULL" if self.value is None else repr(self.value)


@dataclass(frozen=True)
class ColumnRef(Expr):
    name: str
    table: str | None = None

    @property
    def qualified(self) -> str:
        return f"{self.table}.{self.name}" if self.table else self.name

    def __str__(self) -> str:
        return self.qualified


@dataclass(frozen=True)
class BinaryOp(Expr):
    op: str
    left: Expr
    right: Expr

    def __str__(self) -> str:
        return f"({self.left} {self.op} {self.right})"


@dataclass(frozen=True)
class UnaryOp(Expr):
    op: str
    operand: Expr

    def __str__(self) -> str:
        return f"{self.op} {self.operand}"


@dataclass(frozen=True)
class IsNull(Expr):
    operand: Expr
    negated: bool = False

    def __str__(self) -> str:
        return f"({self.operand} IS {'NOT ' if self.negated else ''}NULL)"


@dataclass(frozen=True)
class Aggregate(Expr):
    """COUNT/SUM/AVG/MIN/MAX. `arg is None` means COUNT(*)."""

    func: str
    arg: Expr | None

    def __str__(self) -> str:
        return f"{self.func}({self.arg if self.arg is not None else '*'})"


# ---------------------------------------------------------------- statements


class Statement:
    """Base class for all top-level statements."""


@dataclass
class CreateTable(Statement):
    name: str
    columns: list[Column]
    if_not_exists: bool = False


@dataclass
class DropTable(Statement):
    name: str
    if_exists: bool = False


@dataclass
class CreateIndex(Statement):
    name: str
    table: str
    column: str
    if_not_exists: bool = False


@dataclass
class Insert(Statement):
    table: str
    columns: list[str] | None
    rows: list[list[Expr]]


@dataclass
class Delete(Statement):
    table: str
    where: Expr | None = None


@dataclass
class Update(Statement):
    table: str
    assignments: list[tuple[str, Expr]]
    where: Expr | None = None


@dataclass
class TableRef:
    name: str
    alias: str | None = None

    @property
    def key(self) -> str:
        return self.alias or self.name


@dataclass
class Join:
    table: TableRef
    on: Expr


@dataclass
class SelectItem:
    expr: Expr | None  # None means `*`
    alias: str | None = None
    star_table: str | None = None  # for `t.*`

    @property
    def is_star(self) -> bool:
        return self.expr is None


@dataclass
class Select(Statement):
    items: list[SelectItem]
    from_: TableRef | None = None
    joins: list[Join] = field(default_factory=list)
    where: Expr | None = None
    group_by: list[Expr] = field(default_factory=list)
    having: Expr | None = None
    order_by: list[tuple[Expr, bool]] = field(default_factory=list)  # (expr, ascending)
    limit: int | None = None


@dataclass
class Explain(Statement):
    statement: Statement
