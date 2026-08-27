"""Column types and the row <-> bytes codec used by heap files.

A record is laid out as a null bitmap followed by the non-null values in
column order. Nothing here knows about pages; the heap file decides where
the resulting blob lives.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from .errors import StorageError

Row = tuple[Any, ...]


class DataType(StrEnum):
    INT = "INT"
    FLOAT = "FLOAT"
    TEXT = "TEXT"
    BOOL = "BOOL"


@dataclass(frozen=True)
class Column:
    name: str
    type: DataType

    def to_dict(self) -> dict[str, str]:
        return {"name": self.name, "type": self.type.value}

    @staticmethod
    def from_dict(d: dict[str, str]) -> Column:
        return Column(d["name"], DataType(d["type"]))


@dataclass(frozen=True)
class Schema:
    columns: tuple[Column, ...]

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(c.name for c in self.columns)

    def index_of(self, name: str) -> int:
        for i, c in enumerate(self.columns):
            if c.name == name:
                return i
        raise StorageError(f"no column named {name!r}")

    def __len__(self) -> int:
        return len(self.columns)


def coerce(value: Any, type_: DataType) -> Any:
    """Widen a Python value into the column's declared type, or fail loudly."""
    if value is None:
        return None
    if type_ is DataType.INT:
        if isinstance(value, bool) or not isinstance(value, int):
            raise StorageError(f"{value!r} is not an INT")
        return value
    if type_ is DataType.FLOAT:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise StorageError(f"{value!r} is not a FLOAT")
        return float(value)
    if type_ is DataType.TEXT:
        if not isinstance(value, str):
            raise StorageError(f"{value!r} is not TEXT")
        return value
    if not isinstance(value, bool):
        raise StorageError(f"{value!r} is not a BOOL")
    return value


def encode_row(schema: Schema, row: Row) -> bytes:
    if len(row) != len(schema):
        raise StorageError(f"expected {len(schema)} values, got {len(row)}")
    n_bitmap = (len(schema) + 7) // 8
    bitmap = bytearray(n_bitmap)
    body = bytearray()
    for i, (col, value) in enumerate(zip(schema.columns, row, strict=True)):
        if value is None:
            bitmap[i // 8] |= 1 << (i % 8)
            continue
        value = coerce(value, col.type)
        if col.type is DataType.INT:
            body += struct.pack("<q", value)
        elif col.type is DataType.FLOAT:
            body += struct.pack("<d", value)
        elif col.type is DataType.BOOL:
            body += b"\x01" if value else b"\x00"
        else:
            raw = value.encode("utf-8")
            if len(raw) > 0xFFFF:
                raise StorageError("TEXT value exceeds 65535 bytes")
            body += struct.pack("<H", len(raw)) + raw
    return bytes(bitmap) + bytes(body)


def decode_row(schema: Schema, blob: bytes) -> Row:
    n_bitmap = (len(schema) + 7) // 8
    bitmap = blob[:n_bitmap]
    pos = n_bitmap
    out: list[Any] = []
    for i, col in enumerate(schema.columns):
        if bitmap[i // 8] & (1 << (i % 8)):
            out.append(None)
            continue
        if col.type is DataType.INT:
            (v,) = struct.unpack_from("<q", blob, pos)
            pos += 8
        elif col.type is DataType.FLOAT:
            (v,) = struct.unpack_from("<d", blob, pos)
            pos += 8
        elif col.type is DataType.BOOL:
            v = blob[pos] == 1
            pos += 1
        else:
            (length,) = struct.unpack_from("<H", blob, pos)
            pos += 2
            v = blob[pos : pos + length].decode("utf-8")
            pos += length
        out.append(v)
    return tuple(out)
