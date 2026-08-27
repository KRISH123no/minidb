"""Lexer and parser."""

import pytest

from minidb import ast
from minidb.errors import ParseError
from minidb.lexer import TokenType, tokenize
from minidb.parser import parse


def test_tokenizes_strings_numbers_and_comments():
    tokens = tokenize("SELECT 'it''s', 3.5, 7 FROM t -- trailing comment")
    values = [t.value for t in tokens if t.type is not TokenType.EOF]
    assert values == ["select", "it's", ",", 3.5, ",", 7, "from", "t"]


def test_quoted_identifiers_keep_their_case():
    tokens = tokenize('SELECT "MixedCase" FROM t')
    assert tokens[1].value == "MixedCase"
    assert tokens[1].type is TokenType.IDENT


@pytest.mark.parametrize("sql", ["SELECT 'unterminated", "SELECT #", 'SELECT "open'])
def test_lexer_errors(sql):
    with pytest.raises(ParseError):
        tokenize(sql)


def test_create_table_columns():
    stmt = parse("CREATE TABLE t (a INT, b VARCHAR(255), c FLOAT, d BOOL)")
    assert isinstance(stmt, ast.CreateTable)
    assert [c.name for c in stmt.columns] == ["a", "b", "c", "d"]
    assert [c.type.value for c in stmt.columns] == ["INT", "TEXT", "FLOAT", "BOOL"]


def test_precedence_binds_and_tighter_than_or():
    stmt = parse("SELECT * FROM t WHERE a = 1 OR b = 2 AND c = 3")
    assert str(stmt.where) == "((a = 1) OR ((b = 2) AND (c = 3)))"


def test_arithmetic_precedence_and_parentheses():
    assert str(parse("SELECT 1 + 2 * 3").items[0].expr) == "(1 + (2 * 3))"
    assert str(parse("SELECT (1 + 2) * 3").items[0].expr) == "((1 + 2) * 3)"


def test_is_null_and_not():
    where = parse("SELECT * FROM t WHERE NOT a IS NOT NULL").where
    assert str(where) == "NOT (a IS NOT NULL)"


def test_full_select_shape():
    stmt = parse(
        "SELECT u.name, COUNT(*) AS n FROM users u JOIN orders o ON u.id = o.user_id "
        "WHERE u.score > 3 GROUP BY u.name HAVING COUNT(*) > 1 ORDER BY n DESC LIMIT 5"
    )
    assert stmt.from_.name == "users" and stmt.from_.alias == "u"
    assert len(stmt.joins) == 1 and stmt.joins[0].table.name == "orders"
    assert stmt.items[1].alias == "n"
    assert stmt.group_by and stmt.having is not None
    assert stmt.order_by[0][1] is False  # DESC
    assert stmt.limit == 5


def test_insert_multiple_rows():
    stmt = parse("INSERT INTO t (a, b) VALUES (1, 'x'), (2, 'y')")
    assert stmt.columns == ["a", "b"]
    assert len(stmt.rows) == 2


def test_explain_wraps_a_statement():
    stmt = parse("EXPLAIN SELECT * FROM t")
    assert isinstance(stmt, ast.Explain)
    assert isinstance(stmt.statement, ast.Select)


def test_star_forms():
    assert parse("SELECT * FROM t").items[0].is_star
    item = parse("SELECT t.* FROM t").items[0]
    assert item.is_star and item.star_table == "t"


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT",
        "SELECT * FROM",
        "CREATE TABLE t (a NOSUCHTYPE)",
        "INSERT INTO t VALUES 1",
        "SELECT * FROM t LIMIT 1.5",
        "SELECT SUM(*) FROM t",
        "SELECT * FROM t extra junk",
    ],
)
def test_parse_errors(sql):
    with pytest.raises(ParseError):
        parse(sql)
