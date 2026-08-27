"""Slotted-page heap file: the physical storage for one table.

Page 0 holds a magic header. Every later page is a slotted page:

    +--------------------------------------------------+
    | slot_count | free_end | slot[0] | slot[1] | ...   |
    +---------------------------------------+----------+
    |            free space                  |  ... r1 | r0 |
    +--------------------------------------------------+

Slots grow forwards from the page header, record bytes grow backwards from
the end of the page. A slot with length 0 is a tombstone. Deleting a record
frees its slot but not its bytes: the page is compacted only when the table
is rewritten. That is a deliberate simplification, and it is why UPDATE
overwrites in place whenever the new record is no larger than the old one.
"""

from __future__ import annotations

import struct
from collections.abc import Iterator
from typing import NamedTuple

from .errors import StorageError
from .pager import PAGE_SIZE, Pager

MAGIC = b"MDHEAP01"
HEADER_SIZE = 4
SLOT_SIZE = 4


class RID(NamedTuple):
    """Record identifier: which page, which slot."""

    page_id: int
    slot_id: int


def _slot_count(page: bytearray) -> int:
    return struct.unpack_from("<H", page, 0)[0]


def _free_end(page: bytearray) -> int:
    return struct.unpack_from("<H", page, 2)[0]


def _init_page(page: bytearray) -> None:
    struct.pack_into("<HH", page, 0, 0, PAGE_SIZE)


def _slot(page: bytearray, slot_id: int) -> tuple[int, int]:
    off, length = struct.unpack_from("<HH", page, HEADER_SIZE + slot_id * SLOT_SIZE)
    return off, length


def _set_slot(page: bytearray, slot_id: int, off: int, length: int) -> None:
    struct.pack_into("<HH", page, HEADER_SIZE + slot_id * SLOT_SIZE, off, length)


class HeapFile:
    """Insert/scan/delete over a file of slotted pages."""

    def __init__(self, path: str) -> None:
        self.pager = Pager(path)
        header = self.pager.read_page(0)
        if self.pager.is_new:
            header[0 : len(MAGIC)] = MAGIC
            self.pager.write_page(0, header)
        elif bytes(header[0 : len(MAGIC)]) != MAGIC:
            raise StorageError(f"{path} is not a minidb heap file")
        self._insert_hint = 1 if self.pager.num_pages > 1 else None

    # ------------------------------------------------------------------ write

    def insert(self, blob: bytes) -> RID:
        need = len(blob)
        if need > PAGE_SIZE - HEADER_SIZE - SLOT_SIZE:
            raise StorageError(f"record of {need} bytes does not fit in a page")
        order = []
        if self._insert_hint is not None:
            order.append(self._insert_hint)
        order += [p for p in range(1, self.pager.num_pages) if p != self._insert_hint]
        for page_id in order:
            page = self.pager.read_page(page_id)
            rid = self._try_insert(page, page_id, blob)
            if rid is not None:
                self.pager.write_page(page_id, page)
                self._insert_hint = page_id
                return rid
        page_id = self.pager.allocate()
        page = bytearray(PAGE_SIZE)
        _init_page(page)
        rid = self._try_insert(page, page_id, blob)
        if rid is None:  # pragma: no cover - guarded by the size check above
            raise StorageError("record does not fit in an empty page")
        self.pager.write_page(page_id, page)
        self._insert_hint = page_id
        return rid

    def _try_insert(self, page: bytearray, page_id: int, blob: bytes) -> RID | None:
        count = _slot_count(page)
        free_end = _free_end(page)
        slots_end = HEADER_SIZE + (count + 1) * SLOT_SIZE
        if free_end - len(blob) < slots_end:
            return None
        start = free_end - len(blob)
        page[start : start + len(blob)] = blob
        struct.pack_into("<H", page, 2, start)
        _set_slot(page, count, start, len(blob))
        struct.pack_into("<H", page, 0, count + 1)
        return RID(page_id, count)

    def delete(self, rid: RID) -> None:
        page = self.pager.read_page(rid.page_id)
        if rid.slot_id >= _slot_count(page):
            raise StorageError(f"no slot {rid.slot_id} on page {rid.page_id}")
        off, _ = _slot(page, rid.slot_id)
        _set_slot(page, rid.slot_id, off, 0)
        self.pager.write_page(rid.page_id, page)

    def update(self, rid: RID, blob: bytes) -> RID:
        """Overwrite in place when the new record is no larger, else relocate."""
        page = self.pager.read_page(rid.page_id)
        off, length = _slot(page, rid.slot_id)
        if length == 0:
            raise StorageError(f"record {rid} was deleted")
        if len(blob) <= length:
            page[off : off + len(blob)] = blob
            _set_slot(page, rid.slot_id, off, len(blob))
            self.pager.write_page(rid.page_id, page)
            return rid
        self.delete(rid)
        return self.insert(blob)

    # ------------------------------------------------------------------- read

    def get(self, rid: RID) -> bytes | None:
        page = self.pager.read_page(rid.page_id)
        if rid.slot_id >= _slot_count(page):
            return None
        off, length = _slot(page, rid.slot_id)
        if length == 0:
            return None
        return bytes(page[off : off + length])

    def scan(self) -> Iterator[tuple[RID, bytes]]:
        for page_id in range(1, self.pager.num_pages):
            page = self.pager.read_page(page_id)
            for slot_id in range(_slot_count(page)):
                off, length = _slot(page, slot_id)
                if length == 0:
                    continue
                yield RID(page_id, slot_id), bytes(page[off : off + length])

    # ------------------------------------------------------------------ admin

    def flush(self) -> None:
        self.pager.flush()

    def close(self) -> None:
        self.pager.close()
