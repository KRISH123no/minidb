"""The shell: table rendering, dot commands and the -c/-f entry points."""

from minidb.cli import format_value, main, render
from minidb.database import Result


def test_format_value_covers_each_type():
    assert format_value(None) == "NULL"
    assert format_value(True) == "true"
    assert format_value(2.50) == "2.5"
    assert format_value("x") == "x"


def test_render_draws_an_aligned_table():
    result = Result(columns=["a", "bb"], rows=[(1, "xyz"), (None, "y")])
    lines = render(result).splitlines()
    assert lines[1] == "| a    | bb  |"
    assert lines[3] == "| 1    | xyz |"
    assert lines[4] == "| NULL | y   |"
    assert lines[-1] == "2 row(s)"


def test_render_falls_back_to_the_message():
    assert render(Result(message="created table t")) == "created table t"


def test_command_mode(capsys):
    assert main(["-c", "SELECT 1 + 1 AS two"]) == 0
    assert "two" in capsys.readouterr().out


def test_command_mode_reports_errors(capsys):
    assert main(["-c", "SELECT * FROM ghost"]) == 1
    assert "error:" in capsys.readouterr().err


def test_script_mode(tmp_path, capsys):
    script = tmp_path / "seed.sql"
    script.write_text(
        "CREATE TABLE t (id INT, name TEXT);\n"
        "INSERT INTO t VALUES (1, 'semi; colon inside a string');\n"
        "SELECT name FROM t;\n"
    )
    assert main([str(tmp_path / "db"), "-f", str(script)]) == 0
    out = capsys.readouterr().out
    assert "semi; colon inside a string" in out


def test_dot_commands(db, capsys):
    db.execute("CREATE TABLE t (a INT, b TEXT)")
    db.execute("CREATE INDEX idx ON t (a)")
    from minidb.cli import handle_dot_command

    assert handle_dot_command(db, ".tables") is True
    assert "t" in capsys.readouterr().out
    handle_dot_command(db, ".schema")
    out = capsys.readouterr().out
    assert "t(a INT, b TEXT)" in out and "index idx on (a)" in out
    handle_dot_command(db, ".indexes")
    assert "idx" in capsys.readouterr().out
    handle_dot_command(db, ".help")
    assert ".tables" in capsys.readouterr().out
    handle_dot_command(db, ".nope")
    assert "unknown command" in capsys.readouterr().out
    assert handle_dot_command(db, ".exit") is False


def test_repl_runs_statements_until_eof(db, monkeypatch, capsys):
    from minidb import cli

    lines = iter(
        ["CREATE TABLE t (a INT);", "INSERT INTO t VALUES (1);", "SELECT a FROM t;", ".exit"]
    )
    monkeypatch.setattr("builtins.input", lambda prompt="": next(lines))
    cli.repl(db)
    out = capsys.readouterr().out
    assert "1 row(s)" in out
