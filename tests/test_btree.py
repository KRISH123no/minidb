"""B+ tree: ordering, duplicates, ranges, deletes and persistence."""

import random

import pytest

from minidb.btree import BPlusTree
from minidb.errors import StorageError
from minidb.heap import RID
from minidb.record import DataType


def make(tmp_path, type_=DataType.INT, name="i.idx"):
    return BPlusTree(str(tmp_path / name), type_)


def test_empty_tree_finds_nothing(tmp_path):
    tree = make(tmp_path)
    assert list(tree.search(1)) == []
    assert list(tree.range(0, 100)) == []
    assert tree.height() == 1


def test_insert_and_search_single(tmp_path):
    tree = make(tmp_path)
    tree.insert(42, RID(1, 0))
    assert list(tree.search(42)) == [RID(1, 0)]
    assert list(tree.search(41)) == []


def test_grows_beyond_one_node_and_stays_sorted(tmp_path):
    tree = make(tmp_path)
    keys = list(range(500))
    random.Random(1).shuffle(keys)
    for i, k in enumerate(keys):
        tree.insert(k, RID(1, i % 60))
    assert tree.height() >= 2
    assert [k for k, _ in tree.items()] == sorted(keys)


def test_duplicate_keys_survive_splits(tmp_path):
    """A split can cut a run of equal keys, so lookups must walk the leaf chain."""
    tree = make(tmp_path)
    expected = []
    for i in range(200):
        rid = RID(i // 40 + 1, i % 40)
        tree.insert(7, rid)
        expected.append(rid)
    tree.insert(1, RID(99, 1))
    tree.insert(9, RID(99, 2))
    assert sorted(tree.search(7)) == sorted(expected)


def test_matches_a_reference_dict_under_random_load(tmp_path):
    rng = random.Random(20240815)
    tree = make(tmp_path)
    reference: dict[int, list[RID]] = {}
    for i in range(4000):
        key = rng.randint(0, 300)
        rid = RID(i // 50 + 1, i % 50)
        tree.insert(key, rid)
        reference.setdefault(key, []).append(rid)
    for key in reference:
        assert sorted(tree.search(key)) == sorted(reference[key])
    assert list(tree.search(1000)) == []


@pytest.mark.parametrize(
    "low,high,include_low,include_high",
    [
        (50, 120, True, True),
        (50, 120, False, False),
        (None, 30, True, True),
        (280, None, True, True),
    ],
)
def test_range_bounds(tmp_path, low, high, include_low, include_high):
    tree = make(tmp_path)
    for k in range(0, 300, 3):
        tree.insert(k, RID(1, k % 50))
    got = sorted({rid for rid in tree.range(low, high, include_low, include_high)})
    expected_keys = [
        k
        for k in range(0, 300, 3)
        if (low is None or (k > low or (k == low and include_low)))
        and (high is None or (k < high or (k == high and include_high)))
    ]
    assert got == sorted({RID(1, k % 50) for k in expected_keys})


def test_delete_removes_only_the_matching_entry(tmp_path):
    tree = make(tmp_path)
    tree.insert(5, RID(1, 1))
    tree.insert(5, RID(1, 2))
    assert tree.delete(5, RID(1, 1)) is True
    assert list(tree.search(5)) == [RID(1, 2)]
    assert tree.delete(5, RID(9, 9)) is False
    assert tree.delete(404, RID(1, 1)) is False


def test_persists_across_reopen(tmp_path):
    tree = make(tmp_path)
    for k in range(300):
        tree.insert(k, RID(1, k % 50))
    height = tree.height()
    tree.close()

    reopened = BPlusTree(str(tmp_path / "i.idx"), DataType.INT)
    assert reopened.height() == height
    assert [k for k, _ in reopened.items()] == list(range(300))


def test_text_and_float_keys(tmp_path):
    words = BPlusTree(str(tmp_path / "w.idx"), DataType.TEXT)
    for i, w in enumerate(["pear", "apple", "fig", "apple", "quince"]):
        words.insert(w, RID(1, i))
    assert [k for k, _ in words.items()] == ["apple", "apple", "fig", "pear", "quince"]

    floats = BPlusTree(str(tmp_path / "f.idx"), DataType.FLOAT)
    for i, f in enumerate([2.5, -1.0, 0.0]):
        floats.insert(f, RID(1, i))
    assert [k for k, _ in floats.items()] == [-1.0, 0.0, 2.5]


def test_rejects_null_and_oversized_keys(tmp_path):
    tree = make(tmp_path, DataType.TEXT)
    with pytest.raises(StorageError):
        tree.insert(None, RID(1, 0))
    with pytest.raises(StorageError):
        tree.insert("x" * 200, RID(1, 0))


def test_rejects_reopening_with_the_wrong_key_type(tmp_path):
    make(tmp_path).close()
    with pytest.raises(StorageError):
        BPlusTree(str(tmp_path / "i.idx"), DataType.TEXT)
