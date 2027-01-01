"""Areas as a source: the repository's parts, grouped from the index itself (see areas.py).

It runs last, so it sees what every other source added, and it needs nothing but the index. The
areas are worked out again when files were added or removed or the references changed noticeably;
an edit inside a file does not move a folder from one area to another.
"""
from __future__ import annotations

import json

from . import areas
from .index import ROLE_TEST, Index
from .sources import Source, plural, register

NAME = "areas"
MIN_FILES = 120


class AreasSource(Source):
    name = NAME
    title = "areas"
    provides = ("areas",)
    order = 90
    version = 1
    independent = True        # another source reading its input again is no reason to regroup

    def locate(self, idx: Index) -> str:
        # a small repository is described well enough by its folder layout
        n = idx.conn().execute("SELECT COUNT(*) FROM files WHERE role != ?", (ROLE_TEST,)).fetchone()[0]
        return idx.root if n >= MIN_FILES else ""

    def signature(self, idx: Index, where: str) -> str:
        c = idx.conn()
        nfiles, last = c.execute("SELECT COUNT(*), COALESCE(MAX(id), 0) FROM files").fetchone()
        nrefs = c.execute("SELECT COUNT(*) FROM refs").fetchone()[0]
        return f"{nfiles}:{last}:{nrefs // 500}"

    def ingest(self, idx: Index, where: str) -> dict:
        found = areas.build(idx)
        c = idx.conn()
        with idx._write_lock:
            c.execute("DELETE FROM notes WHERE layer=?", (NAME,))
            c.executemany("INSERT INTO notes VALUES(?, ?, ?, ?)",
                          [(f"{k:03d}", areas.KIND, json.dumps(a, separators=(",", ":")), NAME)
                           for k, a in enumerate(found, 1)])
            c.commit()
        return {"areas": len(found), "files": 0, "in_areas": sum(a["files"] for a in found)}

    def clear(self, idx: Index):
        idx.conn().execute("DELETE FROM notes WHERE layer=?", (NAME,))

    def summary(self, stats: dict) -> str:
        n = stats.get("areas") or 0
        return f"{plural(n, 'area')} covering {stats.get('in_areas', 0):,} code files" if n else "too small to need areas"


register(AreasSource())
