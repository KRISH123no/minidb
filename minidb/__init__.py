"""minidb — a small relational database engine written from scratch.

    >>> from minidb import Database
    >>> db = Database()
    >>> db.execute("CREATE TABLE t (id INT, name TEXT)").message
    'created table t'
    >>> db.execute("INSERT INTO t VALUES (1, 'ada')").row_count
    1
    >>> db.execute("SELECT name FROM t WHERE id = 1").rows
    [('ada',)]
"""

from .database import Database, Result
from .errors import CatalogError, MiniDBError, ParseError, PlanError, StorageError
from .record import Column, DataType, Schema

__version__ = "0.1.0"

__all__ = [
    "Database",
    "Result",
    "Column",
    "DataType",
    "Schema",
    "MiniDBError",
    "ParseError",
    "PlanError",
    "CatalogError",
    "StorageError",
]
