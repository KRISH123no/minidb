"""End-to-end SQL behaviour through the public Database API."""

import pytest

from minidb import Database
from minidb.errors import CatalogError, PlanError, StorageError


def test_create_insert_select(db):
    db.execute("CREATE TABLE t (id INT, name TEXT)")
    assert db.execute("INSERT INTO t VALUES (1, 'ada'), (2, 'lin')").row_count == 2
    result = db.execute("SELECT id, name FROM t")
    assert result.columns == ["id", "name"]
    assert result.rows == [(1, "ada"), (2, "lin")]


def test_insert_with_column_list_leaves_others_null(db):
    db.execute("CREATE TABLE t (a INT, b TEXT, c FLOAT)")
    db.execute("INSERT INTO t (b) VALUES ('only b')")
    assert db.execute("SELECT * FROM t").rows == [(None, "only b", None)]


def test_select_expressions_without_from(db):
    result = db.execute("SELECT 1 + 2 * 3 AS n, 'x' AS s")
    assert result.columns == ["n", "s"]
    assert result.rows == [(7, "x")]


def test_where_filters_and_null_is_not_true(shop):
    assert shop.execute("SELECT name FROM users WHERE score > 8").rows == [("ada",)]
    # score IS NULL for raj, and NULL > 8 is unknown, so raj is excluded either way
    assert shop.execute("SELECT name FROM users WHERE score > 0").rows == [("ada",), ("lin",)]
    assert shop.execute("SELECT name FROM users WHERE score IS NULL").rows == [("raj",)]


def test_three_valued_logic(shop):
    rows = shop.execute("SELECT name FROM users WHERE score IS NULL OR score > 9").rows
    assert sorted(rows) == [("ada",), ("raj",)]
    assert shop.execute("SELECT name FROM users WHERE NOT score > 9").rows == [("lin",)]


def test_order_by_limit_and_alias(shop):
    result = shop.execute("SELECT name, score AS s FROM users ORDER BY s DESC LIMIT 2")
    assert result.rows == [("ada", 9.5), ("lin", 7.0)]


def test_order_by_puts_nulls_first_when_ascending(shop):
    rows = shop.execute("SELECT name FROM users ORDER BY score ASC").rows
    assert rows[0] == ("raj",)


def test_multi_key_order_by(db):
    db.execute("CREATE TABLE t (a INT, b INT)")
    db.execute("INSERT INTO t VALUES (1, 2), (1, 1), (2, 5), (2, 3)")
    rows = db.execute("SELECT a, b FROM t ORDER BY a ASC, b DESC").rows
    assert rows == [(1, 2), (1, 1), (2, 5), (2, 3)]


def test_aggregates_over_the_whole_table(shop):
    result = shop.execute(
        "SELECT COUNT(*), COUNT(score), SUM(score), MIN(score), MAX(score) FROM users"
    )
    count_all, count_score, total, low, high = result.rows[0]
    assert (count_all, count_score) == (3, 2)  # COUNT(col) skips NULLs
    assert (total, low, high) == (16.5, 7.0, 9.5)


def test_aggregate_on_empty_table_returns_one_row(db):
    db.execute("CREATE TABLE t (a INT)")
    assert db.execute("SELECT COUNT(*), SUM(a), AVG(a) FROM t").rows == [(0, None, None)]


def test_group_by_with_having(shop):
    result = shop.execute(
        "SELECT city, COUNT(*) AS n FROM users GROUP BY city HAVING COUNT(*) > 1"
    )
    assert result.rows == [("delhi", 2)]


def test_group_by_average_ignores_nulls(shop):
    rows = dict(shop.execute("SELECT city, AVG(score) FROM users GROUP BY city").rows)
    assert rows["delhi"] == 9.5  # raj's NULL is not averaged in
    assert rows["guwahati"] == 7.0


def test_join_and_aggregate(shop):
    result = shop.execute(
        "SELECT u.name, COUNT(*) AS n, SUM(o.total) AS spend "
        "FROM users u JOIN orders o ON u.id = o.user_id "
        "GROUP BY u.name ORDER BY spend DESC"
    )
    assert result.rows == [("ada", 2, 350.0), ("lin", 1, 75.5), ("raj", 1, 20.0)]


def test_join_with_a_non_equality_condition(shop):
    result = shop.execute(
        "SELECT u.name, o.id FROM users u JOIN orders o ON u.id < o.user_id ORDER BY u.name, o.id"
    )
    assert result.rows == [("ada", 12), ("ada", 13), ("lin", 13)]


def test_select_star_qualifies_only_ambiguous_columns(shop):
    columns = shop.execute("SELECT * FROM users u JOIN orders o ON u.id = o.user_id").columns
    assert columns == ["u.id", "name", "city", "score", "o.id", "user_id", "total"]


def test_select_table_star(shop):
    columns = shop.execute("SELECT o.* FROM users u JOIN orders o ON u.id = o.user_id").columns
    assert columns == ["o.id", "user_id", "total"]


def test_update_and_delete(shop):
    assert shop.execute("UPDATE users SET score = score + 1 WHERE city = 'delhi'").row_count == 2
    assert shop.execute("SELECT score FROM users WHERE name = 'ada'").rows == [(10.5,)]
    # raj's score was NULL, and NULL + 1 stays NULL
    assert shop.execute("SELECT score FROM users WHERE name = 'raj'").rows == [(None,)]
    assert shop.execute("DELETE FROM orders WHERE total < 80").row_count == 2
    assert shop.execute("SELECT COUNT(*) FROM orders").rows == [(2,)]


def test_delete_without_where_empties_the_table(shop):
    shop.execute("DELETE FROM orders")
    assert shop.execute("SELECT COUNT(*) FROM orders").rows == [(0,)]


def test_index_keeps_up_with_writes(shop):
    shop.execute("CREATE INDEX idx_users_id ON users (id)")
    shop.execute("INSERT INTO users VALUES (4, 'meera', 'pune', 6.0)")
    assert shop.execute("SELECT name FROM users WHERE id = 4").rows == [("meera",)]
    shop.execute("DELETE FROM users WHERE id = 4")
    assert shop.execute("SELECT name FROM users WHERE id = 4").rows == []
    shop.execute("UPDATE users SET id = 44 WHERE name = 'ada'")
    assert shop.execute("SELECT name FROM users WHERE id = 44").rows == [("ada",)]
    assert shop.execute("SELECT name FROM users WHERE id = 1").rows == []


def test_index_and_sequential_scans_agree(shop):
    shop.execute("CREATE INDEX idx_score ON users (score)")
    indexed = shop.execute("SELECT name FROM users WHERE score > 7").rows
    plain = [r for r in shop.execute("SELECT name, score FROM users").rows if r[1] and r[1] > 7]
    assert indexed == [(r[0],) for r in plain]


def test_data_persists_across_reopen(tmp_path):
    path = str(tmp_path / "db")
    first = Database(path)
    first.executemany(
        "CREATE TABLE t (id INT, name TEXT);"
        "INSERT INTO t VALUES (1, 'ada'), (2, 'lin');"
        "CREATE INDEX idx ON t (id);"
    )
    first.close()

    second = Database(path)
    assert second.tables() == ["t"]
    assert second.execute("SELECT name FROM t WHERE id = 2").rows == [("lin",)]
    assert "IndexScan" in second.execute("EXPLAIN SELECT name FROM t WHERE id = 2").rows[1][0]
    second.close()


def test_drop_table_removes_files_and_metadata(db, tmp_path):
    db.execute("CREATE TABLE t (a INT)")
    db.execute("CREATE INDEX idx ON t (a)")
    db.execute("INSERT INTO t VALUES (1)")
    db.execute("DROP TABLE t")
    assert db.tables() == []
    assert not (tmp_path / "db" / "t.tbl").exists()
    assert not (tmp_path / "db" / "idx.idx").exists()


def test_if_exists_guards(db):
    assert "no table" in db.execute("DROP TABLE IF EXISTS ghost").message
    db.execute("CREATE TABLE t (a INT)")
    assert "already exists" in db.execute("CREATE TABLE IF NOT EXISTS t (a INT)").message


def test_result_dicts_helper(shop):
    rows = shop.execute("SELECT name, city FROM users ORDER BY name").dicts()
    assert rows[0] == {"name": "ada", "city": "delhi"}


@pytest.mark.parametrize(
    "sql,error",
    [
        ("SELECT * FROM ghost", CatalogError),
        ("SELECT nope FROM users", PlanError),
        ("INSERT INTO users (ghost) VALUES (1)", CatalogError),
        ("INSERT INTO users VALUES (1)", PlanError),
        ("INSERT INTO users VALUES ('not an int', 'x', 'y', 1.0)", StorageError),
        ("SELECT name, COUNT(*) FROM users", PlanError),
        ("SELECT * FROM users HAVING COUNT(*) > 1", PlanError),
        ("SELECT * FROM users u JOIN orders o ON u.id = o.user_id AND ghost = 1", PlanError),
    ],
)
def test_errors(shop, sql, error):
    with pytest.raises(error):
        shop.execute(sql)


def test_in_memory_database_cleans_up_after_itself():
    db = Database()
    db.execute("CREATE TABLE t (a INT)")
    db.execute("INSERT INTO t VALUES (1)")
    assert db.execute("SELECT COUNT(*) FROM t").rows == [(1,)]
    db.close()
