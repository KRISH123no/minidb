"""Hand-written SQL tokeniser.

Keywords are case-insensitive; identifiers are folded to lower case unless
they were double-quoted. String literals use single quotes with '' as the
escape, as in standard SQL.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum, auto

from .errors import ParseError

KEYWORDS = {
    "select", "from", "where", "insert", "into", "values", "create", "table",
    "index", "on", "drop", "delete", "update", "set", "and", "or", "not",
    "null", "is", "true", "false", "order", "by", "asc", "desc", "limit",
    "group", "having", "join", "inner", "as", "int", "integer", "float",
    "real", "text", "varchar", "bool", "boolean", "explain", "if", "exists",
    "count", "sum", "avg", "min", "max", "distinct",
}

SYMBOLS = ["<=", ">=", "<>", "!=", "(", ")", ",", ";", "*", "+", "-", "/", "%", "=", "<", ">", "."]


class TokenType(Enum):
    KEYWORD = auto()
    IDENT = auto()
    NUMBER = auto()
    STRING = auto()
    SYMBOL = auto()
    EOF = auto()


@dataclass(frozen=True)
class Token:
    type: TokenType
    value: object
    pos: int

    def __str__(self) -> str:
        return f"{self.type.name}({self.value!r})"


def tokenize(sql: str) -> list[Token]:
    tokens: list[Token] = []
    i = 0
    n = len(sql)
    while i < n:
        ch = sql[i]
        if ch.isspace():
            i += 1
            continue
        if ch == "-" and sql.startswith("--", i):
            while i < n and sql[i] != "\n":
                i += 1
            continue
        start = i
        if ch == "'":
            i += 1
            buf = []
            while True:
                if i >= n:
                    raise ParseError(f"unterminated string starting at {start}")
                if sql[i] == "'":
                    if i + 1 < n and sql[i + 1] == "'":
                        buf.append("'")
                        i += 2
                        continue
                    i += 1
                    break
                buf.append(sql[i])
                i += 1
            tokens.append(Token(TokenType.STRING, "".join(buf), start))
            continue
        if ch == '"':
            i += 1
            buf = []
            while i < n and sql[i] != '"':
                buf.append(sql[i])
                i += 1
            if i >= n:
                raise ParseError(f"unterminated quoted identifier at {start}")
            i += 1
            tokens.append(Token(TokenType.IDENT, "".join(buf), start))
            continue
        if ch.isdigit() or (ch == "." and i + 1 < n and sql[i + 1].isdigit()):
            seen_dot = False
            while i < n and (sql[i].isdigit() or (sql[i] == "." and not seen_dot)):
                seen_dot = seen_dot or sql[i] == "."
                i += 1
            raw = sql[start:i]
            tokens.append(Token(TokenType.NUMBER, float(raw) if seen_dot else int(raw), start))
            continue
        if ch.isalpha() or ch == "_":
            while i < n and (sql[i].isalnum() or sql[i] == "_"):
                i += 1
            word = sql[start:i]
            low = word.lower()
            kind = TokenType.KEYWORD if low in KEYWORDS else TokenType.IDENT
            tokens.append(Token(kind, low, start))
            continue
        for sym in SYMBOLS:
            if sql.startswith(sym, i):
                tokens.append(Token(TokenType.SYMBOL, sym, start))
                i += len(sym)
                break
        else:
            raise ParseError(f"unexpected character {ch!r} at position {i}")
    tokens.append(Token(TokenType.EOF, None, n))
    return tokens
