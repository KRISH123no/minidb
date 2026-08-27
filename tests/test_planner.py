"""The planner's three decisions: pushdown, index selection, join method."""

import pytest

from minidb.executor import (
    Filter,
    HashAggregate,
    HashJoin,
    IndexScan,
    Limit,
    NestedLoopJoin,
    Projection,
    SeqScan,
    Sort,
)


def nodes(plan):
    """Flatten a plan tree into a list of operators."""
    out = [plan]
    for child in plan.children:
        out += nodes(child)
    return out


def kinds(plan):
    return [type(n) for n in nodes(plan)]


def test_plain_scan(shop):
    plan = shop.plan_for("SELECT name FROM users")
    assert kinds(plan) == [Projection, SeqScan]


def test_where_is_pushed_into_the_scan(shop):
    plan = shop.plan_for("SELECT name FROM users WHERE score > 5")
    assert kinds(plan) == [Projection, SeqScan]
    assert Filter not in kinds(plan), "a single-table predicate should not need a Filter"
    assert "score > 5" in plan.explain()[1]


def test_index_is_used_for_equality(shop):
    shop.execute("CREATE INDEX idx_users_id ON users (id)")
    plan = shop.plan_for("SELECT name FROM users WHERE id = 2")
    scan = [n for n in nodes(plan) if isinstance(n, IndexScan)]
    assert scan, "expected an IndexScan"
    assert scan[0].low == scan[0].high == 2
    assert scan[0].predicate_expr is None, "the bound predicate should not be re-checked"


def test_index_is_used_for_a_range(shop):
    shop.execute("CREATE INDEX idx_score ON users (score)")
    plan = shop.plan_for("SELECT name FROM users WHERE score >= 7 AND score < 9")
    scan = [n for n in nodes(plan) if isinstance(n, IndexScan)][0]
    assert (scan.low, scan.include_low) == (7.0, True)
    assert (scan.high, scan.include_high) == (9.0, False)


def test_non_index_predicates_stay_as_a_scan_filter(shop):
    shop.execute("CREATE INDEX idx_users_id ON users (id)")
    plan = shop.plan_for("SELECT name FROM users WHERE id = 1 AND city = 'delhi'")
    scan = [n for n in nodes(plan) if isinstance(n, IndexScan)][0]
    assert str(scan.predicate_expr) == "(city = 'delhi')"


def test_equality_is_preferred_over_a_range(shop):
    shop.execute("CREATE INDEX idx_users_id ON users (id)")
    shop.execute("CREATE INDEX idx_score ON users (score)")
    plan = shop.plan_for("SELECT name FROM users WHERE score > 1 AND id = 2")
    scan = [n for n in nodes(plan) if isinstance(n, IndexScan)][0]
    assert scan.index_name == "idx_users_id"


def test_no_index_means_a_sequential_scan(shop):
    plan = shop.plan_for("SELECT name FROM users WHERE id = 2")
    assert any(isinstance(n, SeqScan) for n in nodes(plan))
    assert not any(isinstance(n, IndexScan) for n in nodes(plan))


def test_index_is_ignored_when_the_literal_has_the_wrong_type(shop):
    shop.execute("CREATE INDEX idx_users_id ON users (id)")
    plan = shop.plan_for("SELECT name FROM users WHERE id = 'two'")
    assert not any(isinstance(n, IndexScan) for n in nodes(plan))


def test_equijoin_becomes_a_hash_join(shop):
    plan = shop.plan_for("SELECT u.name FROM users u JOIN orders o ON u.id = o.user_id")
    assert any(isinstance(n, HashJoin) for n in nodes(plan))


def test_non_equijoin_falls_back_to_nested_loops(shop):
    plan = shop.plan_for("SELECT u.name FROM users u JOIN orders o ON u.id < o.user_id")
    assert any(isinstance(n, NestedLoopJoin) for n in nodes(plan))


def test_single_table_where_clauses_are_pushed_below_the_join(shop):
    plan = shop.plan_for(
        "SELECT u.name FROM users u JOIN orders o ON u.id = o.user_id "
        "WHERE u.city = 'delhi' AND o.total > 50"
    )
    scans = [n for n in nodes(plan) if isinstance(n, SeqScan)]
    assert len(scans) == 2
    assert all(scan.predicate_expr is not None for scan in scans)
    assert not any(isinstance(n, Filter) for n in nodes(plan))


def test_cross_relation_predicates_stay_above_the_join(shop):
    plan = shop.plan_for(
        "SELECT u.name FROM users u JOIN orders o ON u.id = o.user_id WHERE u.score > o.total"
    )
    assert any(isinstance(n, Filter) for n in nodes(plan))


def test_aggregate_and_sort_and_limit_stack_in_order(shop):
    plan = shop.plan_for(
        "SELECT city, COUNT(*) AS n FROM users GROUP BY city ORDER BY n DESC LIMIT 1"
    )
    assert kinds(plan) == [Limit, Projection, Sort, HashAggregate, SeqScan]


def test_explain_output_is_indented_by_depth(shop):
    lines = shop.execute(
        "EXPLAIN SELECT u.name FROM users u JOIN orders o ON u.id = o.user_id"
    ).rows
    text = [line[0] for line in lines]
    assert text[0].startswith("Projection")
    assert any(line.startswith("  HashJoin") for line in text)
    assert any(line.startswith("    SeqScan") for line in text)


def test_limit_stops_reading_early(shop):
    """A LIMIT must not drain its child, which is the point of the iterator model."""
    consumed = 0
    plan = shop.plan_for("SELECT name FROM users LIMIT 1")
    scan = [n for n in nodes(plan) if isinstance(n, SeqScan)][0]
    original = scan.execute

    def counting():
        nonlocal consumed
        for row in original():
            consumed += 1
            yield row

    scan.execute = counting
    assert len(list(plan.execute())) == 1
    assert consumed == 1


@pytest.mark.parametrize("sql", ["SELECT 1 FROM users u JOIN orders o ON true"])
def test_join_without_a_usable_condition_still_plans(shop, sql):
    plan = shop.plan_for(sql)
    assert any(isinstance(n, NestedLoopJoin) for n in nodes(plan))
