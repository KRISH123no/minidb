"""Interactive shell: `python -m minidb [path]`."""

from __future__ import annotations

import argparse
import sys
from typing import Any

from .database import Database, Result
from .errors import MiniDBError

BANNER = "minidb — .help for commands, .exit to quit"


def format_value(value: Any) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        return f"{value:g}"
    return str(value)


def render(result: Result) -> str:
    """Draw a result as an aligned text table."""
    if not result.columns:
        return result.message
    cells = [[format_value(v) for v in row] for row in result.rows]
    widths = [len(c) for c in result.columns]
    for row in cells:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(cell))
    rule = "+" + "+".join("-" * (w + 2) for w in widths) + "+"

    def line(values: list[str]) -> str:
        padded = (v.ljust(w) for v, w in zip(values, widths, strict=True))
        return "| " + " | ".join(padded) + " |"

    lines = [rule, line(result.columns), rule]
    for row in cells:
        lines.append(line(row))
    lines.append(rule)
    lines.append(f"{len(cells)} row(s)")
    return "\n".join(lines)


def handle_dot_command(db: Database, line: str) -> bool:
    """Return False when the shell should exit."""
    parts = line.split()
    command = parts[0]
    if command in (".exit", ".quit"):
        return False
    if command == ".help":
        print(
            "\n".join(
                [
                    ".tables            list tables",
                    ".schema [table]    show column definitions",
                    ".indexes           list indexes",
                    ".exit              quit",
                    "",
                    "Anything else is SQL. EXPLAIN <select> prints the physical plan.",
                ]
            )
        )
    elif command == ".tables":
        print("\n".join(db.tables()) or "(no tables)")
    elif command == ".indexes":
        print("\n".join(db.catalog.index_names()) or "(no indexes)")
    elif command == ".schema":
        names = parts[1:] or db.tables()
        for name in names:
            table = db.catalog.get(name)
            cols = ", ".join(f"{c.name} {c.type.value}" for c in table.schema.columns)
            index_note = "".join(
                f"\n  index {d.name} on ({d.column})" for d, _ in table.indexes.values()
            )
            print(f"{name}({cols}){index_note}")
    else:
        print(f"unknown command {command!r}; try .help")
    return True


def repl(db: Database) -> None:
    print(BANNER)
    buffer: list[str] = []
    while True:
        prompt = "minidb> " if not buffer else "   ...> "
        try:
            line = input(prompt)
        except (EOFError, KeyboardInterrupt):
            print()
            return
        stripped = line.strip()
        if not stripped and not buffer:
            continue
        if stripped.startswith(".") and not buffer:
            if not handle_dot_command(db, stripped):
                return
            continue
        buffer.append(line)
        if not stripped.endswith(";"):
            continue
        sql = "\n".join(buffer).strip().rstrip(";")
        buffer = []
        try:
            print(render(db.execute(sql)))
        except MiniDBError as exc:
            print(f"error: {exc}", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="minidb", description="a small SQL engine")
    parser.add_argument("path", nargs="?", default=":memory:", help="database directory")
    parser.add_argument("-c", "--command", help="run one statement and exit")
    parser.add_argument("-f", "--file", help="run a .sql script and exit")
    args = parser.parse_args(argv)

    db = Database(args.path)
    try:
        if args.command:
            print(render(db.execute(args.command)))
            return 0
        if args.file:
            with open(args.file, encoding="utf-8") as fh:
                for result in db.executemany(fh.read()):
                    print(render(result))
            return 0
        repl(db)
        return 0
    except MiniDBError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        db.close()


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
