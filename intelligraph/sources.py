"""Sources: everything that adds knowledge to an index besides the built-in reader.

The built-in reader (index.py and the scan_* modules) is the base: it needs
nothing installed, so it is always there. A *source* adds facts on top of it:

  code-review-graph  symbols and calls in languages the reader cannot parse, execution flows,
                     and usages in TypeScript/JavaScript the reader did not see
  graphify           usages the reader did not see, named areas
  angular            components, directives and pipes used in templates
  facts files        anything another tool exports in the neutral format of `source_facts.py`

Sources add, they never replace. A fact the reader already has is not stored twice; a fact only a
source knows is stored with the source's name in its `layer` column, so every answer can say where
it comes from and a source can be removed again without touching anything else.

Adding a source is one small file: subclass `Source`, fill in `locate` and `ingest`, call
`register`. Files named `source_*.py` in this package are loaded automatically, and so are `*.py`
files in `<INTELLIGRAPH_HOME>/sources/` (the user's own folder - never the repository being
indexed, which must not be able to run code here).
"""
from __future__ import annotations

import importlib
import importlib.util
import json
import os
import pkgutil
import re
import sys
import zlib

from .index import LAYER_FILE_MTIME, MAX_FILE_BYTES, Index, file_role
from .textutil import norm_path, terms_of

BASE = "scan"                       # the built-in reader's name in the `layer` columns
RESERVED = {BASE, "harvest", "llm"}


class Source:
    """One kind of outside knowledge. Subclass and `register()` an instance."""
    name = ""                 # short id; stored in the `layer` column of every fact it adds
    title = ""                # what people call it
    provides: tuple = ()      # of: symbols, usages, calls, flows, areas, templates, notes
    languages: tuple = ()     # languages it knows about; empty = not tied to a language
    order = 50                # lower runs first; a later source sees the earlier ones' facts
    version = 1               # raise it when the source reads its input differently: everything is read again
    independent = False       # True: only its own signature makes it read again, not an earlier source's change

    def locate(self, idx: Index) -> str:
        """Where this source's input for the repository is; '' when there is none."""
        return ""

    def signature(self, idx: Index, where: str) -> str:
        """Changes when the input changed. Unchanged signature = nothing is read again."""
        return file_signature(where)

    def ingest(self, idx: Index, where: str) -> dict:
        """Replace this source's facts in the index. Returns counts for `status`."""
        raise NotImplementedError

    def clear(self, idx: Index):
        clear_facts(idx, self.name)

    def summary(self, stats: dict) -> str:
        """What it added, in words, for `status` and `graphs`."""
        return counts(stats, ("files", "file"), ("symbols", "symbol"), ("usages", "usage"), ("notes", "note"))


_REGISTRY: dict[str, Source] = {}
_loaded = False


def register(source: Source) -> Source:
    if not source.name or source.name in RESERVED:
        raise ValueError(f"source name {source.name!r} is empty or reserved")
    _REGISTRY[source.name] = source
    return source


def all_sources() -> list[Source]:
    _load()
    return sorted(_REGISTRY.values(), key=lambda s: (s.order, s.name))


def _load():
    global _loaded
    if _loaded:
        return
    _loaded = True
    pkg = sys.modules[__package__]
    for m in pkgutil.iter_modules(pkg.__path__):
        if m.name.startswith("source_"):
            importlib.import_module(f"{__package__}.{m.name}")
    from .workspace import home_dir, log
    folder = os.path.join(home_dir(), "sources")
    if os.path.isdir(folder):
        for fn in sorted(os.listdir(folder)):
            if not fn.endswith(".py") or fn.startswith("_"):
                continue
            try:
                spec = importlib.util.spec_from_file_location(f"intelligraph_user_source_{fn[:-3]}",
                                                              os.path.join(folder, fn))
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
            except Exception as e:           # a broken add-on must not stop the index
                log(f"source {fn} not loaded: {type(e).__name__}: {e}")


# ── running the sources ────────────────────────────────────────────
def layer_dir(idx: Index) -> str:
    """Folder next to the index where graph files can be dropped (used by `intelligraph sync`)."""
    return os.path.splitext(idx.db_path)[0] + ".layers"


def find_input(idx: Index, *candidates: str) -> str:
    for base in (idx.root, layer_dir(idx)):
        for rel in candidates:
            p = os.path.join(base, rel)
            if os.path.isfile(p):
                return p
    return ""


def file_signature(path: str) -> str:
    try:
        s = os.stat(path)
        return f"{path}:{s.st_mtime_ns}:{s.st_size}"
    except OSError:
        return ""


def disabled() -> set:
    """INTELLIGRAPH_SOURCES=off switches every source off; `-crg,-graphify` switches some off."""
    raw = os.environ.get("INTELLIGRAPH_SOURCES", "").strip().lower()
    if raw in ("off", "none", "0", "scan"):
        return {"*"}
    return {p[1:] for p in raw.replace(" ", "").split(",") if p.startswith("-")}


def ingest_all(idx: Index) -> str:
    """Run every source whose input is there. Returns e.g. "scan+crg+ng"."""
    if not os.path.isdir(idx.root):
        # snapshot index (no checkout): its sources were read where it was built
        return idx.meta("layers") or BASE
    off = disabled()
    names = [BASE]
    redo = False          # once a source changed its facts, the ones after it may point at what is gone
    for src in all_sources():
        key = f"{src.name}_sig"
        where = "" if ("*" in off or src.name in off) else _safely(src.locate, idx) or ""
        if not where:
            if idx.meta(key):
                with idx._write_lock:
                    src.clear(idx)
                    idx._recount(idx.conn())
                    idx.set_meta(key, "")
                    idx.set_meta(f"{src.name}_stats", "")
                    idx.conn().commit()
                redo = True
            continue
        sig = _signature(src, idx, where)
        if (redo and not src.independent) or idx.meta(key) != sig:
            redo = redo or not src.independent
            try:
                stats = src.ingest(idx, where) or {}
            except Exception as e:      # whatever it is: a source must never stop the index
                stats = {"error": f"{type(e).__name__}: {str(e)[:200]}"}
                with idx._write_lock:
                    idx.conn().rollback()
                    _safely(src.clear, idx)
                    idx._recount(idx.conn())
                    idx.conn().commit()
            stats.setdefault("commit", idx.meta("commit"))
            # again after reading: a source may keep state that is part of its signature
            idx.set_meta(key, _signature(src, idx, where))
            idx.set_meta(f"{src.name}_stats", json.dumps(stats))
            idx.conn().commit()
        names.append(src.name)
    if redo:
        with idx._write_lock:
            _sweep(idx)
    layers = "+".join(names)
    if idx.meta("layers") != layers:
        idx.set_meta("layers", layers)
        idx.conn().commit()
    return layers


def _signature(src: Source, idx: Index, where: str) -> str:
    return f"v{src.version}|{_safely(src.signature, idx, where) or ''}"


def _safely(fn, *args):
    try:
        return fn(*args)
    except Exception:
        return ""


def stats_of(idx: Index, name: str) -> dict:
    try:
        return json.loads(idx.meta(f"{name}_stats") or "{}") or {}
    except ValueError:
        return {}


def describe(idx: Index) -> list[dict]:
    """One row per source for `status`: is it there, what it added, is it current."""
    out = []
    present = set((idx.meta("layers") or BASE).split("+"))
    head = idx.meta("commit")
    for src in all_sources():
        st = stats_of(idx, src.name)
        row = {"name": src.name, "title": src.title or src.name, "provides": list(src.provides),
               "languages": list(src.languages), "present": src.name in present, "stats": st}
        a, b = str(st.get("commit") or ""), str(head or "")
        if row["present"] and a and b and not (a.startswith(b) or b.startswith(a)):
            row["behind"] = True          # made at another commit than the index is at now
        out.append(row)
    return out


def plural(n: int, word: str) -> str:
    return f"{n:,} {word}" if n == 1 else f"{n:,} {word}s"


def counts(stats: dict, *pairs) -> str:
    """ "252 files, 2,272 symbols" from the keys of a stats dict that are not zero."""
    parts = [plural(stats[k], word) for k, word in pairs if stats.get(k)]
    return ", ".join(parts) if parts else "nothing new"


def report(idx: Index) -> list[str]:
    """One line per source that is there, for people: what it added and whether it is current."""
    lines = []
    by_name = {s.name: s for s in all_sources()}
    for d in describe(idx):
        if not d["present"]:
            continue
        st = d["stats"]
        if st.get("error"):
            lines.append(f"{d['title']}: could not be read ({st['error']})")
            continue
        text = _safely(by_name[d["name"]].summary, st) or "nothing new"
        if d.get("behind"):
            text += f" (made at commit {str(st.get('commit'))[:8]}, the code is at {str(idx.meta('commit'))[:8]}:" \
                    " rebuild it to bring it up to date)"
        lines.append(f"{d['title']}: {text}")
    return lines


# ── helpers for writing facts ──────────────────────────────────────
def clear_facts(idx: Index, name: str):
    """Take one source's facts out. A file it added goes too, unless another source also knows it
    or the reader has taken it over since (then only this source's claim on it goes)."""
    c = idx.conn()
    c.execute("DELETE FROM terms WHERE sym_id IN (SELECT id FROM symbols WHERE layer=?)", (name,))
    c.execute("DELETE FROM symbols WHERE layer=?", (name,))
    c.execute("DELETE FROM refs WHERE layer=?", (name,))
    c.execute("DELETE FROM notes WHERE layer=?", (name,))
    own = [r[0] for r in c.execute("SELECT file_id FROM layer_files WHERE layer=?", (name,))]
    c.execute("DELETE FROM layer_files WHERE layer=?", (name,))
    for fid in own:
        row = c.execute("SELECT mtime FROM files WHERE id=?", (fid,)).fetchone()
        if row is None or row[0] != LAYER_FILE_MTIME:
            continue                                    # gone already, or the reader reads it now
        if c.execute("SELECT 1 FROM layer_files WHERE file_id=? LIMIT 1", (fid,)).fetchone():
            continue                                    # another source knows it too
        c.execute("DELETE FROM terms WHERE sym_id IN (SELECT id FROM symbols WHERE file_id=?)", (fid,))
        for table in ("imports", "fterms", "blobs", "symbols", "refs"):
            c.execute(f"DELETE FROM {table} WHERE file_id=?", (fid,))
        c.execute("DELETE FROM files WHERE id=?", (fid,))


def _sweep(idx: Index):
    """After sources changed: drop what points at a file that is no longer there."""
    c = idx.conn()
    c.execute("DELETE FROM refs WHERE layer != ? AND (file_id NOT IN (SELECT id FROM files)"
              " OR to_file NOT IN (SELECT id FROM files))", (BASE,))
    c.execute("DELETE FROM layer_files WHERE file_id NOT IN (SELECT id FROM files)")
    c.commit()


class Facts:
    """Writes one source's facts into an index and keeps the rule that sources only add:
    a usage the index already has (same file, same line, same target) is counted, not stored."""

    def __init__(self, idx: Index, name: str):
        self.idx, self.name = idx, name
        self.c = idx.conn()
        self.files = {r["path"]: r["id"] for r in self.c.execute("SELECT id, path FROM files")}
        self.added = {"files": 0, "symbols": 0, "usages": 0, "notes": 0}
        self.known = 0            # usages the index already had
        self.unresolved = 0       # usages whose file or target is not in the index
        self.rejected = 0         # usages whose line does not name the target (see usage(check_text=True))
        self._text: tuple = (None, [])
        self._mine: set = set()   # files this source said it knows (see file())
        self._paths: dict | None = None
        self._sym_cache: dict = {}
        self._have: dict = {}     # file id -> {(line, to_file, to_name)} and {(to_file, to_name)}

    # files a source knows and the reader does not read (other languages, templates)
    def file(self, rel: str, lang: str = "", role: int = 0, nlines: int = 0, size: int = 0) -> int | None:
        rel = norm_path(rel)
        if not rel or rel.startswith("/") or ".." in rel.split("/"):
            return None
        fid = self.files.get(rel)
        if fid is not None:
            if fid not in self._mine:
                self._mine.add(fid)       # a file another source added: this one knows it too now
                if self.c.execute("SELECT 1 FROM files WHERE id=? AND mtime=?", (fid, LAYER_FILE_MTIME)).fetchone():
                    self.c.execute("INSERT INTO layer_files SELECT ?, ? WHERE NOT EXISTS"
                                   " (SELECT 1 FROM layer_files WHERE layer=? AND file_id=?)",
                                   (self.name, fid, self.name, fid))
            return fid
        data = b""
        if not nlines or self.idx.snapshot:
            try:
                full = self.idx.abspath(rel)
                if os.path.getsize(full) <= MAX_FILE_BYTES:
                    with open(full, "rb") as f:
                        data = f.read()
                    size, nlines = len(data), data.count(b"\n") + 1
            except OSError:
                pass
        cur = self.c.execute("INSERT INTO files(path, lang, mtime, size, nlines, role) VALUES(?,?,?,?,?,?)",
                             (rel, lang or os.path.splitext(rel)[1].lstrip(".").lower(), LAYER_FILE_MTIME, size,
                              nlines, role or file_role(rel)))
        fid = cur.lastrowid
        self.files[rel] = fid
        self._mine.add(fid)
        if self.idx.snapshot and data:      # an index that must answer without the checkout keeps the text
            self.c.execute("INSERT OR REPLACE INTO blobs VALUES(?, ?)", (fid, zlib.compress(data, 6)))
        self.c.execute("INSERT INTO layer_files VALUES(?, ?)", (self.name, fid))
        self.c.executemany("INSERT INTO fterms VALUES(?, ?)",
                           [(t, fid) for t in set(terms_of(os.path.splitext(rel)[0]))])
        self.added["files"] += 1
        return fid

    def symbol(self, fid: int, name: str, kind: str, line: int = 1, end: int = 0, parent: str = "",
               sig: str = "", doc: str = "", exported: bool = True) -> str:
        qname = f"{parent}.{name}" if parent else name
        line = max(int(line or 1), 1)
        cur = self.c.execute(
            "INSERT INTO symbols(file_id, name, lname, qname, kind, line, end, parent, sig, doc, exported, layer)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (fid, name, name.lower(), qname, kind, line, max(int(end or line), line), parent or "", sig or "",
             (doc or "")[:300], int(bool(exported)), self.name))
        seen = {t: 3 for t in terms_of(name)}
        for t in terms_of(parent or ""):
            seen.setdefault(t, 1)
        for t in terms_of((doc or "")[:300]):
            seen.setdefault(t, 1)
        self.c.executemany("INSERT INTO terms VALUES(?,?,?)", [(t, cur.lastrowid, w) for t, w in seen.items()])
        self.added["symbols"] += 1
        self._sym_cache.pop((fid, qname), None)
        return qname

    def has_symbol(self, fid: int, qname: str) -> bool:
        key = (fid, qname)
        if key not in self._sym_cache:
            self._sym_cache[key] = self.c.execute(
                "SELECT 1 FROM symbols WHERE file_id=? AND qname=? LIMIT 1", key).fetchone() is not None
        return self._sym_cache[key]

    def _known(self, fid: int):
        h = self._have.get(fid)
        if h is None:
            lines, pairs = set(), set()
            for r in self.c.execute("SELECT line, to_file, to_name, member FROM refs WHERE file_id=?", (fid,)):
                lines.add((r[0], r[1], r[2]))
                pairs.add((r[1], r[2]))
                if r[3]:
                    lines.add((r[0], r[1], f"{r[2]}.{r[3]}"))
                    pairs.add((r[1], f"{r[2]}.{r[3]}"))
            h = self._have[fid] = (lines, pairs)
        return h

    def usage(self, fid: int | None, line: int, owner: str, to_fid: int | None, to_qname: str, kind: str = "ref",
              only_new_files: bool = False, check_text: bool = False, member: str = "") -> bool:
        """Record that `owner` in file `fid` uses the symbol `to_qname` of file `to_fid` at `line`.
        Returns True when the fact was new. With only_new_files, a usage in a file that already has
        one of that symbol is left out even on another line (for sources whose lines are imprecise).
        With check_text, the fact is kept only when that line of the file really names the symbol
        (a member as `.name`): a cheap guard against a source that resolved a call to the wrong target.
        With member, what is used is that member of `to_qname` (an input of a component, set in a template)."""
        whole = f"{to_qname}.{member}" if member else to_qname
        if fid is None or to_fid is None or not to_qname or not self.has_symbol(to_fid, whole):
            self.unresolved += 1
            return False
        line = int(line or 0)
        lines, pairs = self._known(fid)
        if (line, to_fid, whole) in lines or ((only_new_files or line <= 0) and (to_fid, whole) in pairs):
            self.known += 1
            return False
        if check_text and line > 0 and not self._names(fid, line, whole):
            self.rejected += 1
            return False
        self.c.execute("INSERT INTO refs(file_id, line, from_name, to_file, to_name, member, kind, flags, layer)"
                       " VALUES(?,?,?,?,?,?,?,0,?)",
                       (fid, max(line, 1), owner or "", to_fid, to_qname, member, kind, self.name))
        lines.add((line, to_fid, whole))
        pairs.add((to_fid, whole))
        self.added["usages"] += 1
        return True

    def _names(self, fid: int, line: int, qname: str) -> bool:
        if self._text[0] != fid:
            if self._paths is None:
                self._paths = {f: p for p, f in self.files.items()}
            try:
                with open(self.idx.abspath(self._paths.get(fid, "")), encoding="utf-8", errors="replace") as f:
                    self._text = (fid, f.read().split("\n"))
            except OSError:
                self._text = (fid, [])
        text = self._text[1]
        if not text:
            return True                     # nothing to check against
        if line > len(text):
            return False
        parent, _, name = qname.rpartition(".")
        pat = (r"[.#]\s*" if parent else r"(?<![\w$.])") + re.escape(name) + r"(?![\w$])"
        return re.search(pat, text[line - 1]) is not None

    def note(self, key: str, kind: str, text: str):
        self.c.execute("INSERT INTO notes VALUES(?, ?, ?, ?)", (key or "", kind, text, self.name))
        self.added["notes"] += 1

    def done(self, **extra) -> dict:
        self.idx._recount(self.c)
        self.c.commit()
        out = dict(self.added, already_known=self.known, unresolved=self.unresolved, **extra)
        if self.rejected:
            out["rejected"] = self.rejected
        if not any(self.added.values()):
            out["nothing"] = True
        return out


def relativizer(idx: Index, paths: list, declared_root: str = ""):
    """Map a source's file paths (absolute, possibly recorded on another machine or OS) to
    repository-relative paths."""
    roots = []
    if declared_root:
        roots.append(norm_path(declared_root).rstrip("/") + "/")
    normed = [norm_path(p) for p in paths if p]
    if normed:
        common = os.path.commonprefix(normed)
        common = common[: common.rfind("/") + 1]
        if common and common not in roots:
            roots.append(common)
    roots.append(idx.root.rstrip("/") + "/")
    known = {r["path"].lower() for r in idx.conn().execute("SELECT path FROM files")}
    chosen = None
    for root in roots:
        sample = [p[len(root):] for p in normed[:400] if p.lower().startswith(root.lower())]
        if not sample:
            continue
        hits = sum(1 for s in sample if s.lower() in known or os.path.exists(os.path.join(idx.root, s)))
        if hits >= max(1, len(sample) // 4):
            chosen = root
            break
    if chosen is None:
        chosen = roots[0] if roots else ""

    def rel(p: str) -> str:
        p = norm_path(p or "")
        if chosen and p.lower().startswith(chosen.lower()):
            return p[len(chosen):]
        return p.lstrip("/") if not os.path.isabs(p) else ""

    return rel
