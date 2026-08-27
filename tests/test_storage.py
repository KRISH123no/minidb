"""Pager, record codec and slotted-page heap file."""

import pytest

from minidb.errors import StorageError
from minidb.heap import HeapFile
from minidb.pager import PAGE_SIZE, Pager
from minidb.record import Column, DataType, Schema, decode_row, encode_row

SCHEMA = Schema(
    (
        Column("i", DataType.INT),
        Column("f", DataType.FLOAT),
        Column("t", DataType.TEXT),
        Column("b", DataType.BOOL),
    )
)


@pytest.mark.parametrize(
    "row",
    [
        (1, 2.5, "hello", True),
        (-2**40, -0.5, "", False),
        (None, None, None, None),
        (0, 0.0, "unicode: नमस्ते", True),
    ],
)
def test_record_roundtrip(row):
    assert decode_row(SCHEMA, encode_row(SCHEMA, row)) == row


def test_record_rejects_wrong_type():
    with pytest.raises(StorageError):
        encode_row(SCHEMA, ("not an int", 1.0, "x", True))


def test_record_rejects_wrong_arity():
    with pytest.raises(StorageError):
        encode_row(SCHEMA, (1, 2.0))


def test_pager_allocates_and_persists(tmp_path):
    path = str(tmp_path / "f.db")
    with Pager(path) as pager:
        assert pager.is_new
        page_id = pager.allocate()
        page = bytearray(PAGE_SIZE)
        page[0:5] = b"hello"
        pager.write_page(page_id, page)
    with Pager(path) as pager:
        assert pager.num_pages == 2
        assert bytes(pager.read_page(page_id)[0:5]) == b"hello"


def test_pager_rejects_out_of_range(tmp_path):
    with Pager(str(tmp_path / "f.db")) as pager:
        with pytest.raises(StorageError):
            pager.read_page(99)
        with pytest.raises(StorageError):
            pager.write_page(0, b"too short")


def test_heap_insert_scan_delete_survive_reopen(tmp_path):
    path = str(tmp_path / "t.tbl")
    heap = HeapFile(path)
    rids = [heap.insert(f"row-{i}".encode()) for i in range(400)]
    heap.delete(rids[5])
    heap.close()

    heap = HeapFile(path)
    rows = dict(heap.scan())
    assert len(rows) == 399
    assert rids[5] not in rows
    assert heap.get(rids[5]) is None
    assert rows[rids[0]] == b"row-0"
    assert heap.pager.num_pages > 2, "400 rows should span several pages"
    heap.close()


def test_heap_update_in_place_keeps_rid(tmp_path):
    heap = HeapFile(str(tmp_path / "t.tbl"))
    rid = heap.insert(b"original")
    assert heap.update(rid, b"short") == rid
    assert heap.get(rid) == b"short"
    heap.close()


def test_heap_update_relocates_when_larger(tmp_path):
    heap = HeapFile(str(tmp_path / "t.tbl"))
    rid = heap.insert(b"small")
    moved = heap.update(rid, b"x" * 500)
    assert moved != rid
    assert heap.get(moved) == b"x" * 500
    assert heap.get(rid) is None
    heap.close()


def test_heap_rejects_oversized_record(tmp_path):
    heap = HeapFile(str(tmp_path / "t.tbl"))
    with pytest.raises(StorageError):
        heap.insert(b"x" * (PAGE_SIZE + 1))
    heap.close()


def test_heap_rejects_foreign_file(tmp_path):
    path = tmp_path / "not-a-heap.tbl"
    path.write_bytes(bytes(PAGE_SIZE))
    with pytest.raises(StorageError):
        HeapFile(str(path))
