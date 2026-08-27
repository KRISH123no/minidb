# minidb

[![CI](https://github.com/KRISH123no/minidb/actions/workflows/ci.yml/badge.svg)](https://github.com/KRISH123no/minidb/actions/workflows/ci.yml)

![minidb choosing an index and running a join](assets/demo.svg)

**A working database, built from nothing.** You give it SQL; it parses the text, works out a
sensible way to run the query, and reads bytes off a disk layout it created itself. No SQLite
underneath, no dependencies at all — the storage engine, the B+ tree, the query planner and the
executor are all in this repository.

Every layer a real database has is here and small enough to read: you can follow one query from
text to bytes on disk in about 2,900 lines.

```
SQL text
   |  lexer, recursive-descent parser
   v
  AST
   |  planner: predicate pushdown, index selection, join method
   v
physical plan  ---- EXPLAIN prints this tree
   |  volcano operators, one tuple at a time
   v
storage: slotted-page heap files + B+ tree indexes
   |  pager
   v
4 KB pages on disk
```

## Quick start

```bash
pip install -e ".[dev]"
python -m minidb ./shop.db -f examples/demo.sql
python -m minidb ./shop.db            # interactive shell
```

```python
from minidb import Database

db = Database("./shop.db")          # or Database() for a throwaway one
db.execute("CREATE TABLE users (id INT, name TEXT, score FLOAT)")
db.execute("INSERT INTO users VALUES (1, 'ada', 9.5), (2, 'lin', 7.0)")
db.execute("CREATE INDEX idx_users_id ON users (id)")

db.execute("SELECT name FROM users WHERE id = 2").rows
# [('lin',)]
```

## The planner is the interesting part

`EXPLAIN` prints the physical plan, so every optimisation is something you can see rather than
something the README claims:

```sql
EXPLAIN SELECT name FROM users WHERE id = 2 AND score > 1;
```

```
Projection(name)
  IndexScan(users using idx_users_id, id = 2, filter=(score > 1))
```

Three rules run over the parse tree:

1. **Predicate pushdown.** The WHERE clause is split on `AND`, and each conjunct is attached to
   the lowest relation that can evaluate it. In a join, `u.city = 'delhi'` is checked while
   scanning `users`, not after the join has already built the row.
2. **Index selection.** A pushed-down `col = literal` or `col > literal` on an indexed column
   becomes a bounded `IndexScan`. The predicate is then *dropped* rather than re-checked, because
   the tree bounds already enforce it. An equality beats a range when both are available.
3. **Join method.** An `ON` clause that is a top-level equality with one side resolvable per input
   becomes a `HashJoin`; anything else falls back to `NestedLoopJoin`.

Expressions are compiled once at plan time into closures over a positional binding, so no AST
walking happens per row.

```sql
EXPLAIN SELECT u.name FROM users u JOIN orders o ON u.id = o.user_id
WHERE u.city = 'delhi' AND o.total > 50;
```

```
Projection(name)
  HashJoin(u.id = o.user_id)
    SeqScan(users AS u, filter=(u.city = 'delhi'))
    SeqScan(orders AS o, filter=(o.total > 50))
```

## What the index buys

`python benchmarks/index_vs_scan.py 50000`, on an M-series Mac, Python 3.13:

| query | SeqScan | IndexScan | speedup |
|---|---:|---:|---:|
| point lookup (`id = 49993`) | 66.34 ms | 0.09 ms | **753×** |
| 50-row range (`id >= n AND id < n+50`) | 74.81 ms | 0.29 ms | **258×** |

50,000 rows load in 1.47 s; the index builds in 2.35 s and the tree is 4 levels deep. Numbers move
with the machine — the script prints its own, so you never have to trust these.

## Supported SQL

| | |
|---|---|
| DDL | `CREATE TABLE`, `DROP TABLE`, `CREATE INDEX`, with `IF [NOT] EXISTS` |
| Types | `INT`, `FLOAT`, `TEXT`, `BOOL`, and `NULL` in any column |
| DML | `INSERT` (multi-row), `UPDATE ... SET`, `DELETE` |
| Queries | `SELECT`, `WHERE`, `INNER JOIN ... ON`, `GROUP BY`, `HAVING`, `ORDER BY` (multi-key, `ASC`/`DESC`), `LIMIT`, aliases, `t.*` |
| Aggregates | `COUNT(*)`, `COUNT(col)`, `SUM`, `AVG`, `MIN`, `MAX` |
| Expressions | arithmetic, comparisons, `AND`/`OR`/`NOT`, `IS [NOT] NULL`, parentheses |
| Introspection | `EXPLAIN <select>`, and `.tables` / `.schema` / `.indexes` in the shell |

`NULL` follows SQL's three-valued logic rather than Python's truthiness: a comparison against
`NULL` is unknown, `AND`/`OR` propagate unknown, and a row survives `WHERE` only when its
predicate is exactly true. `COUNT(*)` counts a row with a `NULL` in it; `COUNT(col)`, `SUM` and
`AVG` skip the `NULL`s.

## What it deliberately does not do

Stating these plainly is part of the design, not an apology for it:

- **No transactions, no WAL, no crash recovery.** Writes hit the page file directly. A crash
  mid-statement can leave a torn page. The catalog is the one exception — it is rewritten through
  a temp file and an atomic rename.
- **No concurrency.** One process, one thread, no locking.
- **Single-column indexes only**, and `TEXT` keys are capped at 64 bytes so a node always fits a
  page.
- **Deletes do not compact.** A deleted row's slot becomes a tombstone and its bytes are only
  reclaimed by rewriting the table; B+ tree nodes are never merged.
- **No subqueries, `OUTER JOIN`, `DISTINCT`, `UNION` or `LIKE`.** The parser rejects them cleanly
  rather than mis-parsing them.
- **Rule-based planning only.** There are no table statistics, so join order is the order you wrote.

## Layout

| File | Lines | Role |
|---|---:|---|
| `pager.py` | 82 | the file as an array of 4 KB pages |
| `heap.py` | 161 | slotted-page table storage, RIDs, tombstones |
| `btree.py` | 318 | on-disk B+ tree: splits, leaf chain, duplicate keys |
| `record.py` | 128 | column types, null bitmap, row codec |
| `catalog.py` | 198 | table/index metadata and the objects that own the files |
| `lexer.py` `parser.py` `ast.py` | 645 | SQL text to AST |
| `expr.py` | 181 | expressions compiled to closures, three-valued logic |
| `planner.py` | 326 | pushdown, index selection, join method |
| `executor.py` | 426 | volcano operators |
| `database.py` `cli.py` | 374 | public API and the shell |

## Tests

104 tests, no network, no fixtures on disk beyond `tmp_path`:

```bash
pytest -q
ruff check .
```

The B+ tree is checked against a reference `dict` under 4,000 randomised inserts with duplicate
keys, and separately for the case a naive implementation gets wrong: a node split that cuts a run
of equal keys in half. The planner tests assert on plan *shape* — that a pushed predicate leaves
no `Filter` behind, that `LIMIT 1` reads exactly one row from its child, that an index is ignored
when the literal's type does not match the column.

## Licence

MIT.
