"""Fixed-size page file.

Every on-disk structure in minidb (heap files and B+ tree index files alike)
is built on top of a Pager. Page 0 is reserved as a file header so that a
structure can persist its own root pointer without a second file.
"""

from __future__ import annotations

import os

from .errors import StorageError

PAGE_SIZE = 4096


class Pager:
    """Random access to a file as an array of PAGE_SIZE byte pages."""

    def __init__(self, path: str) -> None:
        self.path = path
        is_new = not os.path.exists(path)
        if is_new:
            parent = os.path.dirname(os.path.abspath(path))
            os.makedirs(parent, exist_ok=True)
            self._f = open(path, "w+b")
            self._f.write(bytes(PAGE_SIZE))  # page 0: file header
            self._f.flush()
        else:
            self._f = open(path, "r+b")
        self._f.seek(0, os.SEEK_END)
        size = self._f.tell()
        if size % PAGE_SIZE != 0:
            raise StorageError(f"{path} is not a whole number of pages")
        self.num_pages = size // PAGE_SIZE
        self._closed = False
        #: True only when this call created the file. Callers use it to decide
        #: whether to stamp a magic header or to validate the one already there,
        #: so it must not be inferred from the page count: an unrelated file that
        #: happens to be one page long would then be silently adopted.
        self.is_new = is_new

    def read_page(self, page_id: int) -> bytearray:
        if not 0 <= page_id < self.num_pages:
            raise StorageError(f"page {page_id} out of range (have {self.num_pages})")
        self._f.seek(page_id * PAGE_SIZE)
        data = self._f.read(PAGE_SIZE)
        if len(data) != PAGE_SIZE:
            raise StorageError(f"short read on page {page_id}")
        return bytearray(data)

    def write_page(self, page_id: int, data: bytes | bytearray) -> None:
        if len(data) != PAGE_SIZE:
            raise StorageError(f"page write must be exactly {PAGE_SIZE} bytes")
        if not 0 <= page_id < self.num_pages:
            raise StorageError(f"page {page_id} out of range (have {self.num_pages})")
        self._f.seek(page_id * PAGE_SIZE)
        self._f.write(data)

    def allocate(self) -> int:
        """Append a zeroed page and return its id."""
        page_id = self.num_pages
        self._f.seek(page_id * PAGE_SIZE)
        self._f.write(bytes(PAGE_SIZE))
        self.num_pages += 1
        return page_id

    def flush(self) -> None:
        self._f.flush()
        os.fsync(self._f.fileno())

    def close(self) -> None:
        if not self._closed:
            self.flush()
            self._f.close()
            self._closed = True

    def __enter__(self) -> Pager:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
