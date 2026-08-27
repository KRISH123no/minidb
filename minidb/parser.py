"""Recursive-descent SQL parser.

Expressions use precedence climbing over this ladder, loosest first:

    OR  <  AND  <  NOT  <  comparison  <  +/-  <  * / %  <  unary -  <  primary
"""

from __future__ import annotations

from typing import Any

from . import ast
from .errors import ParseError
from .lexer import Token, TokenType, tokenize
from .record import Column, DataType

TYPE_WORDS = {
    "int": DataType.INT,
    "integer": DataType.INT,
    "float": DataType.FLOAT,
    "real": DataType.FLOAT,
    "text": DataType.TEXT,
    "varchar": DataType.TEXT,
    "bool": DataType.BOOL,
    "boolean": DataType.BOOL,
}

COMPARISONS = {"=", "<>", "!=", "<", "<=", ">", ">="}
AGGREGATES = {"count", "sum", "avg", "min", "max"}


class Parser:
    def __init__(self, sql: str) -> None:
        self.tokens: list[Token] = tokenize(sql)
        self.pos = 0

    # ------------------------------------------------------------- primitives

    @property
    def current(self) -> Token:
        return self.tokens[self.pos]

    def advance(self) -> Token:
        tok = self.tokens[self.pos]
        self.pos += 1
        return tok

    def at(self, type_: TokenType, value: Any = None) -> bool:
        tok = self.current
        return tok.type is type_ and (value is None or tok.value == value)

    def at_keyword(self, *words: str) -> bool:
        return self.current.type is TokenType.KEYWORD and self.current.value in words

    def accept(self, type_: TokenType, value: Any = None) -> Token | None:
        if self.at(type_, value):
            return self.advance()
        return None

    def expect(self, type_: TokenType, value: Any = None) -> Token:
        if not self.at(type_, value):
            want = value if value is not None else type_.name
            raise ParseError(f"expected {want!r}, found {self.current}")
        return self.advance()

    def expect_name(self) -> str:
        """Accept an identifier, or a keyword being used as a plain name."""
        tok = self.current
        if tok.type in (TokenType.IDENT, TokenType.KEYWORD):
            self.advance()
            return str(tok.value)
        raise ParseError(f"expected a name, found {tok}")

    # ------------------------------------------------------------- statements

    def parse(self) -> ast.Statement:
        stmt = self.parse_statement()
        self.accept(TokenType.SYMBOL, ";")
        if not self.at(TokenType.EOF):
            raise ParseError(f"unexpected trailing input at {self.current}")
        return stmt

    def parse_statement(self) -> ast.Statement:
        if self.at_keyword("explain"):
            self.advance()
            return ast.Explain(self.parse_statement())
        if self.at_keyword("select"):
            return self.parse_select()
        if self.at_keyword("insert"):
            return self.parse_insert()
        if self.at_keyword("create"):
            return self.parse_create()
        if self.at_keyword("drop"):
            return self.parse_drop()
        if self.at_keyword("delete"):
            return self.parse_delete()
        if self.at_keyword("update"):
            return self.parse_update()
        raise ParseError(f"cannot start a statement with {self.current}")

    def _if_not_exists(self) -> bool:
        if self.at_keyword("if"):
            self.advance()
            self.expect(TokenType.KEYWORD, "not")
            self.expect(TokenType.KEYWORD, "exists")
            return True
        return False

    def parse_create(self) -> ast.Statement:
        self.expect(TokenType.KEYWORD, "create")
        if self.at_keyword("table"):
            self.advance()
            if_not_exists = self._if_not_exists()
            name = self.expect_name()
            self.expect(TokenType.SYMBOL, "(")
            columns: list[Column] = []
            while True:
                col_name = self.expect_name()
                type_word = str(self.current.value)
                if type_word not in TYPE_WORDS:
                    raise ParseError(f"unknown column type {type_word!r}")
                self.advance()
                if self.accept(TokenType.SYMBOL, "("):  # VARCHAR(255) — length ignored
                    self.expect(TokenType.NUMBER)
                    self.expect(TokenType.SYMBOL, ")")
                columns.append(Column(col_name, TYPE_WORDS[type_word]))
                if not self.accept(TokenType.SYMBOL, ","):
                    break
            self.expect(TokenType.SYMBOL, ")")
            return ast.CreateTable(name, columns, if_not_exists)

        self.expect(TokenType.KEYWORD, "index")
        if_not_exists = self._if_not_exists()
        name = self.expect_name()
        self.expect(TokenType.KEYWORD, "on")
        table = self.expect_name()
        self.expect(TokenType.SYMBOL, "(")
        column = self.expect_name()
        self.expect(TokenType.SYMBOL, ")")
        return ast.CreateIndex(name, table, column, if_not_exists)

    def parse_drop(self) -> ast.DropTable:
        self.expect(TokenType.KEYWORD, "drop")
        self.expect(TokenType.KEYWORD, "table")
        if_exists = False
        if self.at_keyword("if"):
            self.advance()
            self.expect(TokenType.KEYWORD, "exists")
            if_exists = True
        return ast.DropTable(self.expect_name(), if_exists)

    def parse_insert(self) -> ast.Insert:
        self.expect(TokenType.KEYWORD, "insert")
        self.expect(TokenType.KEYWORD, "into")
        table = self.expect_name()
        columns: list[str] | None = None
        if self.accept(TokenType.SYMBOL, "("):
            columns = []
            while True:
                columns.append(self.expect_name())
                if not self.accept(TokenType.SYMBOL, ","):
                    break
            self.expect(TokenType.SYMBOL, ")")
        self.expect(TokenType.KEYWORD, "values")
        rows: list[list[ast.Expr]] = []
        while True:
            self.expect(TokenType.SYMBOL, "(")
            values: list[ast.Expr] = []
            while True:
                values.append(self.parse_expr())
                if not self.accept(TokenType.SYMBOL, ","):
                    break
            self.expect(TokenType.SYMBOL, ")")
            rows.append(values)
            if not self.accept(TokenType.SYMBOL, ","):
                break
        return ast.Insert(table, columns, rows)

    def parse_delete(self) -> ast.Delete:
        self.expect(TokenType.KEYWORD, "delete")
        self.expect(TokenType.KEYWORD, "from")
        table = self.expect_name()
        where = self.parse_expr() if self.accept(TokenType.KEYWORD, "where") else None
        return ast.Delete(table, where)

    def parse_update(self) -> ast.Update:
        self.expect(TokenType.KEYWORD, "update")
        table = self.expect_name()
        self.expect(TokenType.KEYWORD, "set")
        assignments: list[tuple[str, ast.Expr]] = []
        while True:
            name = self.expect_name()
            self.expect(TokenType.SYMBOL, "=")
            assignments.append((name, self.parse_expr()))
            if not self.accept(TokenType.SYMBOL, ","):
                break
        where = self.parse_expr() if self.accept(TokenType.KEYWORD, "where") else None
        return ast.Update(table, assignments, where)

    def parse_select(self) -> ast.Select:
        self.expect(TokenType.KEYWORD, "select")
        items = [self.parse_select_item()]
        while self.accept(TokenType.SYMBOL, ","):
            items.append(self.parse_select_item())

        select = ast.Select(items)
        if self.accept(TokenType.KEYWORD, "from"):
            select.from_ = self.parse_table_ref()
            while self.at_keyword("join", "inner"):
                self.accept(TokenType.KEYWORD, "inner")
                self.expect(TokenType.KEYWORD, "join")
                table = self.parse_table_ref()
                self.expect(TokenType.KEYWORD, "on")
                select.joins.append(ast.Join(table, self.parse_expr()))
        if self.accept(TokenType.KEYWORD, "where"):
            select.where = self.parse_expr()
        if self.accept(TokenType.KEYWORD, "group"):
            self.expect(TokenType.KEYWORD, "by")
            select.group_by.append(self.parse_expr())
            while self.accept(TokenType.SYMBOL, ","):
                select.group_by.append(self.parse_expr())
        if self.accept(TokenType.KEYWORD, "having"):
            select.having = self.parse_expr()
        if self.accept(TokenType.KEYWORD, "order"):
            self.expect(TokenType.KEYWORD, "by")
            while True:
                expr = self.parse_expr()
                ascending = True
                if self.accept(TokenType.KEYWORD, "desc"):
                    ascending = False
                else:
                    self.accept(TokenType.KEYWORD, "asc")
                select.order_by.append((expr, ascending))
                if not self.accept(TokenType.SYMBOL, ","):
                    break
        if self.accept(TokenType.KEYWORD, "limit"):
            tok = self.expect(TokenType.NUMBER)
            if not isinstance(tok.value, int):
                raise ParseError("LIMIT takes a whole number")
            select.limit = tok.value
        return select

    def parse_select_item(self) -> ast.SelectItem:
        if self.at(TokenType.SYMBOL, "*"):
            self.advance()
            return ast.SelectItem(None)
        if self.at(TokenType.IDENT) and self.tokens[self.pos + 1].value == ".":
            if self.tokens[self.pos + 2].value == "*":
                table = str(self.advance().value)
                self.advance()
                self.advance()
                return ast.SelectItem(None, star_table=table)
        expr = self.parse_expr()
        alias = None
        if self.accept(TokenType.KEYWORD, "as"):
            alias = self.expect_name()
        elif self.at(TokenType.IDENT):
            alias = str(self.advance().value)
        return ast.SelectItem(expr, alias)

    def parse_table_ref(self) -> ast.TableRef:
        name = self.expect_name()
        alias = None
        if self.accept(TokenType.KEYWORD, "as"):
            alias = self.expect_name()
        elif self.at(TokenType.IDENT):
            alias = str(self.advance().value)
        return ast.TableRef(name, alias)

    # ------------------------------------------------------------ expressions

    def parse_expr(self) -> ast.Expr:
        return self.parse_or()

    def parse_or(self) -> ast.Expr:
        left = self.parse_and()
        while self.accept(TokenType.KEYWORD, "or"):
            left = ast.BinaryOp("OR", left, self.parse_and())
        return left

    def parse_and(self) -> ast.Expr:
        left = self.parse_not()
        while self.accept(TokenType.KEYWORD, "and"):
            left = ast.BinaryOp("AND", left, self.parse_not())
        return left

    def parse_not(self) -> ast.Expr:
        if self.accept(TokenType.KEYWORD, "not"):
            return ast.UnaryOp("NOT", self.parse_not())
        return self.parse_comparison()

    def parse_comparison(self) -> ast.Expr:
        left = self.parse_additive()
        if self.at(TokenType.SYMBOL) and self.current.value in COMPARISONS:
            op = str(self.advance().value)
            op = "!=" if op == "<>" else op
            return ast.BinaryOp(op, left, self.parse_additive())
        if self.accept(TokenType.KEYWORD, "is"):
            negated = bool(self.accept(TokenType.KEYWORD, "not"))
            self.expect(TokenType.KEYWORD, "null")
            return ast.IsNull(left, negated)
        return left

    def parse_additive(self) -> ast.Expr:
        left = self.parse_multiplicative()
        while self.at(TokenType.SYMBOL) and self.current.value in ("+", "-"):
            op = str(self.advance().value)
            left = ast.BinaryOp(op, left, self.parse_multiplicative())
        return left

    def parse_multiplicative(self) -> ast.Expr:
        left = self.parse_unary()
        while self.at(TokenType.SYMBOL) and self.current.value in ("*", "/", "%"):
            op = str(self.advance().value)
            left = ast.BinaryOp(op, left, self.parse_unary())
        return left

    def parse_unary(self) -> ast.Expr:
        if self.at(TokenType.SYMBOL, "-"):
            self.advance()
            return ast.UnaryOp("-", self.parse_unary())
        return self.parse_primary()

    def parse_primary(self) -> ast.Expr:
        tok = self.current
        if tok.type is TokenType.NUMBER:
            self.advance()
            return ast.Literal(tok.value)
        if tok.type is TokenType.STRING:
            self.advance()
            return ast.Literal(tok.value)
        if self.accept(TokenType.SYMBOL, "("):
            expr = self.parse_expr()
            self.expect(TokenType.SYMBOL, ")")
            return expr
        if tok.type is TokenType.KEYWORD:
            if tok.value == "null":
                self.advance()
                return ast.Literal(None)
            if tok.value in ("true", "false"):
                self.advance()
                return ast.Literal(tok.value == "true")
            if tok.value in AGGREGATES:
                return self.parse_aggregate()
        if tok.type is TokenType.IDENT:
            self.advance()
            if self.accept(TokenType.SYMBOL, "."):
                return ast.ColumnRef(self.expect_name(), table=str(tok.value))
            return ast.ColumnRef(str(tok.value))
        raise ParseError(f"unexpected {tok} in expression")

    def parse_aggregate(self) -> ast.Aggregate:
        func = str(self.advance().value).upper()
        self.expect(TokenType.SYMBOL, "(")
        if self.at(TokenType.SYMBOL, "*"):
            self.advance()
            self.expect(TokenType.SYMBOL, ")")
            if func != "COUNT":
                raise ParseError(f"{func}(*) is not allowed")
            return ast.Aggregate(func, None)
        arg = self.parse_expr()
        self.expect(TokenType.SYMBOL, ")")
        return ast.Aggregate(func, arg)


def parse(sql: str) -> ast.Statement:
    return Parser(sql).parse()
