"""Measure what the index actually buys, on this machine, right now.

Usage: python benchmarks/index_vs_scan.py [row_count]
"""

from __future__ import annotations

import random
import statistics
import sys
import tempfile
import time

sys.path.insert(0, __file__.rsplit("/benchmarks/", 1)[0])

from minidb import Database  # noqa: E402


def timed(fn, repeats: int = 5) -> float:
    """Median wall-clock milliseconds over `repeats` runs."""
    samples = []
    for _ in range(repeats):
        start = time.perf_counter()
        fn()
        samples.append((time.perf_counter() - start) * 1000)
    return statistics.median(samples)


def main(rows: int = 50_000) -> None:
    rng = random.Random(42)
    with tempfile.TemporaryDirectory() as directory:
        db = Database(directory)
        db.execute("CREATE TABLE events (id INT, actor TEXT, weight FLOAT)")

        start = time.perf_counter()
        batch = []
        for i in range(rows):
            batch.append(f"({i}, 'actor{rng.randint(0, 999)}', {rng.random():.4f})")
            if len(batch) == 500:
                db.execute("INSERT INTO events VALUES " + ", ".join(batch))
                batch = []
        if batch:
            db.execute("INSERT INTO events VALUES " + ", ".join(batch))
        load_s = time.perf_counter() - start

        target = rows - 7
        point = f"SELECT actor FROM events WHERE id = {target}"
        window = f"SELECT COUNT(*) FROM events WHERE id >= {rows // 2} AND id < {rows // 2 + 50}"

        seq_point = timed(lambda: db.execute(point))
        seq_range = timed(lambda: db.execute(window))

        start = time.perf_counter()
        db.execute("CREATE INDEX idx_events_id ON events (id)")
        build_s = time.perf_counter() - start

        idx_point = timed(lambda: db.execute(point))
        idx_range = timed(lambda: db.execute(window))

        tree = db.catalog.get("events").indexes["idx_events_id"][1]

        print(f"rows                 {rows:,}")
        print(f"load                 {load_s:6.2f} s  ({rows / load_s:,.0f} rows/s)")
        print(f"index build          {build_s:6.2f} s")
        print(f"B+ tree height       {tree.height()}")
        print()
        def row(label: str, seq: float, idx: float) -> str:
            return f"{label:<22}{seq:>10.2f}ms{idx:>10.2f}ms{seq / idx:>9.0f}x"

        print(f"{'query':<22}{'SeqScan':>12}{'IndexScan':>12}{'speedup':>10}")
        print(row("point lookup", seq_point, idx_point))
        print(row("50-row range", seq_range, idx_range))
        db.close()


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 50_000)
