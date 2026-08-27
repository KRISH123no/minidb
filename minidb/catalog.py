"""Table and index metadata, plus the objects that own the files on disk.

The catalog itself is a small JSON document next to the data files. It is
rewritten whenever a table or index is created or dropped, so an interrupted
DDL statement leaves either the old catalog or the new one, never a mix.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from .btree import BPlusTree
from .errors import CatalogError
from .heap import RID, HeapFile
from .record import Column, DataType, Row, Schema, decode_row, encode_row


@dataclass(frozen=True)
class IndexDef:
    name: str
    table: str
    column: str


class Table:
    """A heap file plus every B+ tree index defined over it."""

    def __init__(self, directory: str, name: str, schema: Schema, indexes: list[IndexDef]) -> None:
        self.name = name
        self.schema = schema
        self.directory = directory
        self.heap = HeapFile(os.path.join(directory, f"{name}.tbl"))
        self.indexes: dict[str, tuple[IndexDef, BPlusTree]] = {}
        for defn in indexes:
            self._open_index(defn)

    def _open_index(self, defn: IndexDef) -> BPlusTree:
        col_type = self.schema.columns[self.schema.index_of(defn.column)].type
        tree = BPlusTree(os.path.join(self.directory, f"{defn.name}.idx"), col_type)
        self.indexes[defn.name] = (defn, tree)
        return tree

    def index_on(self, column: str) -> tuple[IndexDef, BPlusTree] | None:
        for defn, tree in self.indexes.values():
            if defn.column == column:
                return defn, tree
        return None

    # ------------------------------------------------------------------ writes

    def insert(self, row: Row) -> RID:
        rid = self.heap.insert(encode_row(self.schema, row))
        for defn, tree in self.indexes.values():
            value = row[self.schema.index_of(defn.column)]
            if value is not None:  # NULLs are simply not indexed
                tree.insert(value, rid)
        return rid

    def delete(self, rid: RID) -> None:
        row = self.get(rid)
        if row is None:
            return
        for defn, tree in self.indexes.values():
            value = row[self.schema.index_of(defn.column)]
            if value is not None:
                tree.delete(value, rid)
        self.heap.delete(rid)

    def update(self, rid: RID, row: Row) -> RID:
        self.delete(rid)
        return self.insert(row)

    # ------------------------------------------------------------------- reads

    def get(self, rid: RID) -> Row | None:
        blob = self.heap.get(rid)
        return None if blob is None else decode_row(self.schema, blob)

    def scan(self) -> Iterator[tuple[RID, Row]]:
        for rid, blob in self.heap.scan():
            yield rid, decode_row(self.schema, blob)

    def row_count(self) -> int:
        return sum(1 for _ in self.heap.scan())

    def flush(self) -> None:
        self.heap.flush()
        for _, tree in self.indexes.values():
            tree.flush()

    def close(self) -> None:
        self.heap.close()
        for _, tree in self.indexes.values():
            tree.close()


class Catalog:
    """Owns the set of tables in one database directory."""

    def __init__(self, directory: str) -> None:
        self.directory = directory
        os.makedirs(directory, exist_ok=True)
        self.path = os.path.join(directory, "catalog.json")
        self._meta: dict[str, Any] = {"tables": {}}
        self._tables: dict[str, Table] = {}
        if os.path.exists(self.path):
            with open(self.path, encoding="utf-8") as fh:
                self._meta = json.load(fh)

    def _save(self) -> None:
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(self._meta, fh, indent=2, sort_keys=True)
        os.replace(tmp, self.path)

    @property
    def table_names(self) -> list[str]:
        return sorted(self._meta["tables"])

    def has_table(self, name: str) -> bool:
        return name in self._meta["tables"]

    def get(self, name: str) -> Table:
        if name not in self._meta["tables"]:
            raise CatalogError(f"no such table: {name}")
        if name not in self._tables:
            meta = self._meta["tables"][name]
            schema = Schema(tuple(Column.from_dict(c) for c in meta["columns"]))
            indexes = [IndexDef(i["name"], name, i["column"]) for i in meta["indexes"]]
            self._tables[name] = Table(self.directory, name, schema, indexes)
        return self._tables[name]

    def create_table(self, name: str, columns: list[Column]) -> None:
        if self.has_table(name):
            raise CatalogError(f"table {name} already exists")
        seen: set[str] = set()
        for col in columns:
            if col.name in seen:
                raise CatalogError(f"duplicate column {col.name!r} in {name}")
            seen.add(col.name)
        self._meta["tables"][name] = {
            "columns": [c.to_dict() for c in columns],
            "indexes": [],
        }
        self._save()

    def drop_table(self, name: str) -> None:
        if not self.has_table(name):
            raise CatalogError(f"no such table: {name}")
        table = self.get(name)
        table.close()
        for suffix in [f"{name}.tbl"] + [f"{d.name}.idx" for d, _ in table.indexes.values()]:
            path = os.path.join(self.directory, suffix)
            if os.path.exists(path):
                os.remove(path)
        del self._tables[name]
        del self._meta["tables"][name]
        self._save()

    def create_index(self, index_name: str, table_name: str, column: str) -> int:
        table = self.get(table_name)
        if index_name in table.indexes:
            raise CatalogError(f"index {index_name} already exists")
        if column not in table.schema.names:
            raise CatalogError(f"no column {column!r} on {table_name}")
        defn = IndexDef(index_name, table_name, column)
        tree = table._open_index(defn)
        col_index = table.schema.index_of(column)
        indexed = 0
        for rid, row in table.scan():  # backfill the rows that are already there
            if row[col_index] is not None:
                tree.insert(row[col_index], rid)
                indexed += 1
        tree.flush()
        self._meta["tables"][table_name]["indexes"].append({"name": index_name, "column": column})
        self._save()
        return indexed

    def index_names(self) -> list[str]:
        return sorted(
            i["name"] for meta in self._meta["tables"].values() for i in meta["indexes"]
        )

    def flush(self) -> None:
        for table in self._tables.values():
            table.flush()

    def close(self) -> None:
        for table in self._tables.values():
            table.close()
        self._tables.clear()


__all__ = ["Catalog", "Table", "IndexDef", "Column", "DataType", "Schema", "RID"]
