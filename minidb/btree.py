"""A disk-backed B+ tree, used as a secondary index over a heap file.

Keys are single column values; payloads are RIDs pointing into the table's
heap file. Duplicate keys are allowed, which is the interesting part: a split
may cut a run of equal keys in half, so lookups descend to the *leftmost*
leaf that could hold the key and then walk the leaf chain forward. That keeps
equality search correct without forcing unique keys.

Deletes remove the entry from its leaf but never merge underfull nodes. The
tree therefore only grows in height; rebuilding the index compacts it.
"""

from __future__ import annotations

import bisect
import struct
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

from .errors import StorageError
from .heap import RID
from .pager import PAGE_SIZE, Pager
from .record import DataType

MAGIC = b"MDBTREE1"
LEAF = 0
INTERNAL = 1
NO_PAGE = 0xFFFFFFFF

LEAF_ORDER = 32
INTERNAL_ORDER = 32
MAX_TEXT_KEY = 64

_TAGS = {DataType.INT: 0, DataType.FLOAT: 1, DataType.TEXT: 2, DataType.BOOL: 3}
_TAGS_INV = {v: k for k, v in _TAGS.items()}


def encode_key(value: Any, type_: DataType) -> bytes:
    if value is None:
        raise StorageError("NULL cannot be used as an index key")
    tag = _TAGS[type_]
    if type_ is DataType.INT:
        return bytes([tag]) + struct.pack("<q", value)
    if type_ is DataType.FLOAT:
        return bytes([tag]) + struct.pack("<d", float(value))
    if type_ is DataType.BOOL:
        return bytes([tag]) + (b"\x01" if value else b"\x00")
    raw = value.encode("utf-8")
    if len(raw) > MAX_TEXT_KEY:
        raise StorageError(f"TEXT index keys are limited to {MAX_TEXT_KEY} bytes")
    return bytes([tag]) + struct.pack("<H", len(raw)) + raw


def decode_key(buf: bytes, pos: int) -> tuple[Any, int]:
    type_ = _TAGS_INV[buf[pos]]
    pos += 1
    if type_ is DataType.INT:
        (v,) = struct.unpack_from("<q", buf, pos)
        return v, pos + 8
    if type_ is DataType.FLOAT:
        (v,) = struct.unpack_from("<d", buf, pos)
        return v, pos + 8
    if type_ is DataType.BOOL:
        return buf[pos] == 1, pos + 1
    (length,) = struct.unpack_from("<H", buf, pos)
    pos += 2
    return buf[pos : pos + length].decode("utf-8"), pos + length


@dataclass
class Node:
    is_leaf: bool
    keys: list[Any] = field(default_factory=list)
    # leaf only
    rids: list[RID] = field(default_factory=list)
    next_leaf: int = NO_PAGE
    # internal only
    children: list[int] = field(default_factory=list)


def encode_node(node: Node, key_type: DataType) -> bytes:
    out = bytearray(PAGE_SIZE)
    if node.is_leaf:
        struct.pack_into("<BHI", out, 0, LEAF, len(node.keys), node.next_leaf)
        pos = 7
        for key, rid in zip(node.keys, node.rids, strict=True):
            blob = encode_key(key, key_type) + struct.pack("<IH", rid.page_id, rid.slot_id)
            out[pos : pos + len(blob)] = blob
            pos += len(blob)
    else:
        struct.pack_into("<BH", out, 0, INTERNAL, len(node.keys))
        pos = 3
        struct.pack_into("<I", out, pos, node.children[0])
        pos += 4
        for key, child in zip(node.keys, node.children[1:], strict=True):
            blob = encode_key(key, key_type) + struct.pack("<I", child)
            out[pos : pos + len(blob)] = blob
            pos += len(blob)
    if pos > PAGE_SIZE:  # pragma: no cover - orders are sized to prevent this
        raise StorageError("node overflowed its page")
    return bytes(out)


def decode_node(buf: bytes) -> Node:
    kind = buf[0]
    if kind == LEAF:
        _, count, next_leaf = struct.unpack_from("<BHI", buf, 0)
        node = Node(is_leaf=True, next_leaf=next_leaf)
        pos = 7
        for _ in range(count):
            key, pos = decode_key(buf, pos)
            page_id, slot_id = struct.unpack_from("<IH", buf, pos)
            pos += 6
            node.keys.append(key)
            node.rids.append(RID(page_id, slot_id))
        return node
    _, count = struct.unpack_from("<BH", buf, 0)
    node = Node(is_leaf=False)
    pos = 3
    (first,) = struct.unpack_from("<I", buf, pos)
    pos += 4
    node.children.append(first)
    for _ in range(count):
        key, pos = decode_key(buf, pos)
        (child,) = struct.unpack_from("<I", buf, pos)
        pos += 4
        node.keys.append(key)
        node.children.append(child)
    return node


class BPlusTree:
    """Persistent B+ tree keyed on one column."""

    def __init__(self, path: str, key_type: DataType) -> None:
        self.pager = Pager(path)
        self.key_type = key_type
        header = self.pager.read_page(0)
        if self.pager.is_new:
            root = self.pager.allocate()
            self.pager.write_page(root, encode_node(Node(is_leaf=True), key_type))
            header[0:8] = MAGIC
            struct.pack_into("<IB", header, 8, root, _TAGS[key_type])
            self.pager.write_page(0, header)
            self.root = root
        else:
            if bytes(header[0:8]) != MAGIC:
                raise StorageError(f"{path} is not a minidb index file")
            self.root, tag = struct.unpack_from("<IB", header, 8)
            if _TAGS_INV[tag] is not key_type:
                raise StorageError(
                    f"index was built on {_TAGS_INV[tag].value}, opened as {key_type.value}"
                )

    # ----------------------------------------------------------------- helpers

    def _load(self, page_id: int) -> Node:
        return decode_node(self.pager.read_page(page_id))

    def _store(self, page_id: int, node: Node) -> None:
        self.pager.write_page(page_id, encode_node(node, self.key_type))

    def _set_root(self, page_id: int) -> None:
        header = self.pager.read_page(0)
        struct.pack_into("<I", header, 8, page_id)
        self.pager.write_page(0, header)
        self.root = page_id

    def _leftmost_leaf_for(self, key: Any) -> int:
        page_id = self.root
        node = self._load(page_id)
        while not node.is_leaf:
            i = bisect.bisect_left(node.keys, key)
            page_id = node.children[i]
            node = self._load(page_id)
        return page_id

    # ------------------------------------------------------------------ insert

    def insert(self, key: Any, rid: RID) -> None:
        if key is None:
            raise StorageError("NULL cannot be used as an index key")
        split = self._insert(self.root, key, rid)
        if split is not None:
            sep, right = split
            new_root = self.pager.allocate()
            self._store(new_root, Node(is_leaf=False, keys=[sep], children=[self.root, right]))
            self._set_root(new_root)

    def _insert(self, page_id: int, key: Any, rid: RID) -> tuple[Any, int] | None:
        node = self._load(page_id)
        if node.is_leaf:
            i = bisect.bisect_right(node.keys, key)
            node.keys.insert(i, key)
            node.rids.insert(i, rid)
            if len(node.keys) <= LEAF_ORDER:
                self._store(page_id, node)
                return None
            mid = len(node.keys) // 2
            right = Node(
                is_leaf=True,
                keys=node.keys[mid:],
                rids=node.rids[mid:],
                next_leaf=node.next_leaf,
            )
            right_id = self.pager.allocate()
            node.keys = node.keys[:mid]
            node.rids = node.rids[:mid]
            node.next_leaf = right_id
            self._store(page_id, node)
            self._store(right_id, right)
            return right.keys[0], right_id

        i = bisect.bisect_right(node.keys, key)
        split = self._insert(node.children[i], key, rid)
        if split is None:
            return None
        sep, right_child = split
        node.keys.insert(i, sep)
        node.children.insert(i + 1, right_child)
        if len(node.keys) <= INTERNAL_ORDER:
            self._store(page_id, node)
            return None
        mid = len(node.keys) // 2
        sep_up = node.keys[mid]
        right = Node(
            is_leaf=False,
            keys=node.keys[mid + 1 :],
            children=node.children[mid + 1 :],
        )
        right_id = self.pager.allocate()
        node.keys = node.keys[:mid]
        node.children = node.children[: mid + 1]
        self._store(page_id, node)
        self._store(right_id, right)
        return sep_up, right_id

    # ------------------------------------------------------------------ search

    def search(self, key: Any) -> Iterator[RID]:
        """Yield every RID stored under `key`, duplicates included."""
        page_id = self._leftmost_leaf_for(key)
        while page_id != NO_PAGE:
            node = self._load(page_id)
            for k, rid in zip(node.keys, node.rids, strict=True):
                if k == key:
                    yield rid
                elif k > key:
                    return
            page_id = node.next_leaf

    def range(
        self,
        low: Any = None,
        high: Any = None,
        include_low: bool = True,
        include_high: bool = True,
    ) -> Iterator[RID]:
        """Yield RIDs in key order between `low` and `high` (either may be None)."""
        page_id = self._leftmost_leaf_for(low) if low is not None else self._first_leaf()
        while page_id != NO_PAGE:
            node = self._load(page_id)
            for k, rid in zip(node.keys, node.rids, strict=True):
                if low is not None and (k < low or (k == low and not include_low)):
                    continue
                if high is not None and (k > high or (k == high and not include_high)):
                    return
                yield rid
            page_id = node.next_leaf

    def _first_leaf(self) -> int:
        page_id = self.root
        node = self._load(page_id)
        while not node.is_leaf:
            page_id = node.children[0]
            node = self._load(page_id)
        return page_id

    def items(self) -> Iterator[tuple[Any, RID]]:
        page_id = self._first_leaf()
        while page_id != NO_PAGE:
            node = self._load(page_id)
            yield from zip(node.keys, node.rids, strict=True)
            page_id = node.next_leaf

    # ------------------------------------------------------------------ delete

    def delete(self, key: Any, rid: RID) -> bool:
        page_id = self._leftmost_leaf_for(key)
        while page_id != NO_PAGE:
            node = self._load(page_id)
            for i, (k, r) in enumerate(zip(node.keys, node.rids, strict=True)):
                if k == key and r == rid:
                    del node.keys[i]
                    del node.rids[i]
                    self._store(page_id, node)
                    return True
                if k > key:
                    return False
            page_id = node.next_leaf
        return False

    # ------------------------------------------------------------------- admin

    def height(self) -> int:
        h = 1
        node = self._load(self.root)
        while not node.is_leaf:
            h += 1
            node = self._load(node.children[0])
        return h

    def flush(self) -> None:
        self.pager.flush()

    def close(self) -> None:
        self.pager.close()
