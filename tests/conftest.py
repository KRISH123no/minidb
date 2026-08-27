import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from minidb import Database  # noqa: E402


@pytest.fixture
def db(tmp_path):
    database = Database(str(tmp_path / "db"))
    yield database
    database.close()


@pytest.fixture
def shop(db):
    """A two-table fixture with NULLs and a duplicate city."""
    db.executemany(
        """
        CREATE TABLE users (id INT, name TEXT, city TEXT, score FLOAT);
        CREATE TABLE orders (id INT, user_id INT, total FLOAT);
        INSERT INTO users VALUES
            (1, 'ada', 'delhi', 9.5),
            (2, 'lin', 'guwahati', 7.0),
            (3, 'raj', 'delhi', NULL);
        INSERT INTO orders VALUES
            (10, 1, 250.0), (11, 1, 100.0), (12, 2, 75.5), (13, 3, 20.0);
        """
    )
    return db
