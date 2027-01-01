"""The per-repository index: files, symbols, imports and resolved references.

Built by the stdlib-only scanners; what other sources know (Angular templates,
code-review-graph, graphify, facts files) is added by `sources.py`. Everything is stored repo-relative in
one SQLite file, so an index is valid wherever the repository is checked out.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
import zlib
from bisect import bisect_right

from . import scan_js, scan_md, scan_py
from .textutil import norm_path, terms_of

SCHEMA_VERSION = "17"      # bump on any scanner or schema change: forces a clean rebuild
# Windows: do not flash a console window each time git is run from a GUI client
_QUIET = {"creationflags": 0x08000000} if os.name == "nt" else {}

LANG_BY_EXT = dict(scan_js.LANG_BY_EXT)
LANG_BY_EXT.update({".py": "py", ".pyi": "py", ".md": "md", ".mdx": "md"})
JS_EXTS = (".ts", ".tsx", ".d.ts", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs")

SKIP_DIRS = frozenset("""
node_modules .git .hg .svn dist build out target coverage .next .nuxt .nx .turbo .cache
.venv venv env __pycache__ .mypy_cache .pytest_cache .tox .idea .vscode .gradle bower_components
.code-review-graph graphify-out .intelligraph storybook-static .angular .output tmp
""".split())
GIT_SKIP_DIRS = frozenset("node_modules bower_components .git __pycache__ .code-review-graph graphify-out .intelligraph storybook-static".split())
MAX_FILE_BYTES = 1_500_000

_TEST_RE = re.compile(
    r"(^|/)(tests?|__tests__|__mocks__|spec|specs|e2e|cypress|playwright|fixtures|testing|test-utils|testutils)(/|$)"
    r"|\.(test|spec|e2e|stories|story|cy)\.[a-z]+$|(^|/)(test_[^/]*|[^/]*_test|conftest)\.py$",
    re.I,
)
# Side files rank below product code. `tools` counts only at the top of the repository (build tooling):
# deeper down it is usually a feature folder (`libs/tools/send`, `contrib/chat/common/tools`). `migrations`
# counts only for the generated kind (Django, SQL); hand-written migration code is product code.
_SIDE_RE = re.compile(
    r"(^|/)(examples?|samples?|demos?|docs?|website|scripts?|benchmarks?|bench|vendor|third_party|generated|__generated__)(/|$)"
    r"|^tools/|(^|/)migrations/[^/]*\.(py|sql)$"
    r"|\.(gen|generated|pb|min)\.[a-z]+$|\.d\.ts$|(^|/)[^/]*\.config\.[a-z]+$",
    re.I,
)

ROLE_SOURCE, ROLE_TEST, ROLE_SIDE = 0, 1, 2
LAYER_FILE_MTIME = -1.0      # files.mtime marker for files known only through an ingested layer

_EXHAUSTIVE_BEFORE = re.compile(
    r"(?:Record<\s*|\bin\s+(?:keyof\s+)?(?:typeof\s+)?|Object\.(?:keys|values|entries)\(\s*"
    r"|\bcase\s+|\bkeyof\s+(?:typeof\s+)?|\bsatisfies\s+|Exclude<\s*|Extract<\s*|\bswitch\s*\([^)]*)$"
)
_TYPE_BEFORE = re.compile(r"(?::|\||&|\bas|\bis|\bkeyof|\btypeof|\bsatisfies|\bextends|<|,|=>|\bof)\s*$")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS files(
  id INTEGER PRIMARY KEY, path TEXT UNIQUE, lang TEXT, mtime REAL, size INTEGER,
  nlines INTEGER, role INTEGER, pkg TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS symbols(
  id INTEGER PRIMARY KEY, file_id INTEGER, name TEXT, lname TEXT, qname TEXT, kind TEXT,
  line INTEGER, end INTEGER, parent TEXT, sig TEXT, doc TEXT, exported INTEGER,
  layer TEXT DEFAULT 'scan', nrefs INTEGER DEFAULT 0, nfiles INTEGER DEFAULT 0);
CREATE INDEX IF NOT EXISTS symbols_lname ON symbols(lname);
CREATE INDEX IF NOT EXISTS symbols_file ON symbols(file_id);
CREATE TABLE IF NOT EXISTS exports(file_id INTEGER, name TEXT, local TEXT);
CREATE INDEX IF NOT EXISTS exports_file ON exports(file_id);
CREATE TABLE IF NOT EXISTS imports(
  file_id INTEGER, line INTEGER, spec TEXT, target INTEGER, names TEXT,
  reexport INTEGER, star INTEGER, end INTEGER);
CREATE INDEX IF NOT EXISTS imports_file ON imports(file_id);
CREATE INDEX IF NOT EXISTS imports_target ON imports(target);
CREATE INDEX IF NOT EXISTS imports_spec ON imports(spec);
CREATE TABLE IF NOT EXISTS refs(
  file_id INTEGER, line INTEGER, from_name TEXT, to_file INTEGER, to_name TEXT,
  member TEXT DEFAULT '', kind TEXT, flags INTEGER DEFAULT 0, layer TEXT DEFAULT 'scan');
CREATE INDEX IF NOT EXISTS refs_to ON refs(to_file, to_name);
CREATE INDEX IF NOT EXISTS refs_from ON refs(file_id, from_name);
CREATE TABLE IF NOT EXISTS terms(term TEXT, sym_id INTEGER, w INTEGER);
CREATE INDEX IF NOT EXISTS terms_term ON terms(term);
CREATE TABLE IF NOT EXISTS fterms(term TEXT, file_id INTEGER);
CREATE INDEX IF NOT EXISTS fterms_term ON fterms(term);
CREATE TABLE IF NOT EXISTS packages(name TEXT, dir TEXT, entry TEXT);
CREATE TABLE IF NOT EXISTS aliases(pattern TEXT, target TEXT, base TEXT);
CREATE TABLE IF NOT EXISTS notes(key TEXT, kind TEXT, text TEXT, layer TEXT);
CREATE INDEX IF NOT EXISTS notes_key ON notes(key);
CREATE TABLE IF NOT EXISTS layer_files(layer TEXT, file_id INTEGER);
CREATE TABLE IF NOT EXISTS source_cache(source TEXT, path TEXT, sig TEXT, data TEXT, PRIMARY KEY(source, path));
CREATE TABLE IF NOT EXISTS blobs(file_id INTEGER PRIMARY KEY, data BLOB);
CREATE TABLE IF NOT EXISTS maccess(name TEXT, file_id INTEGER);
CREATE INDEX IF NOT EXISTS maccess_name ON maccess(name);
"""


def file_role(path: str) -> int:
    if _TEST_RE.search(path):
        return ROLE_TEST
    if _SIDE_RE.search(path) or path.lower().endswith((".md", ".mdx")):
        return ROLE_SIDE
    return ROLE_SOURCE


def lang_of(path: str) -> str:
    low = path.lower()
    if low.endswith(".d.ts"):
        return "ts"
    return LANG_BY_EXT.get(os.path.splitext(low)[1], "")


def scan_text(text: str, lang: str):
    if lang == "py":
        return scan_py.scan(text, lang)
    if lang == "md":
        return scan_md.scan(text, lang)
    return scan_js.scan(text, lang)


def read_text(path: str) -> str:
    with open(path, "rb") as f:
        data = f.read()
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    return data.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")


def git_head(root: str) -> dict:
    """Branch and commit of a checkout, read straight from .git (no subprocess, so it is cheap
    enough to do on every build). {} when `root` is not a git checkout."""
    try:
        gitdir = os.path.join(root, ".git")
        if os.path.isfile(gitdir):                       # worktree or submodule: "gitdir: <path>"
            with open(gitdir, encoding="utf-8") as f:
                line = f.read().strip()
            if not line.startswith("gitdir:"):
                return {}
            gitdir = os.path.normpath(os.path.join(root, line[7:].strip()))
        with open(os.path.join(gitdir, "HEAD"), encoding="utf-8") as f:
            head = f.read().strip()
        if not head.startswith("ref:"):
            return {"branch": "", "commit": head[:40]}    # detached
        ref = head[4:].strip()
        branch = ref[len("refs/heads/"):] if ref.startswith("refs/heads/") else ref
        common = gitdir
        cd = os.path.join(gitdir, "commondir")
        if os.path.isfile(cd):
            with open(cd, encoding="utf-8") as f:
                common = os.path.normpath(os.path.join(gitdir, f.read().strip()))
        for base in (gitdir, common):
            try:
                with open(os.path.join(base, *ref.split("/")), encoding="utf-8") as f:
                    return {"branch": branch, "commit": f.read().strip()[:40]}
            except OSError:
                pass
        try:
            with open(os.path.join(common, "packed-refs"), encoding="utf-8") as f:
                for ln in f:
                    if ln.rstrip().endswith(" " + ref):
                        return {"branch": branch, "commit": ln.split(" ", 1)[0][:40]}
        except OSError:
            pass
        return {"branch": branch, "commit": ""}           # a branch with no commit yet
    except (OSError, UnicodeDecodeError):
        return {}


def list_source_files(root: str) -> list[str]:
    """Repo-relative paths of indexable files. Uses git when available so the
    repository's own ignore rules apply; falls back to a filtered walk."""
    paths: list[str] = []
    try:
        if os.path.isdir(os.path.join(root, ".git")) or os.path.isfile(os.path.join(root, ".git")):
            res = subprocess.run(
                ["git", "-c", "core.quotepath=off", "ls-files", "-co", "--exclude-standard"],
                cwd=root, capture_output=True, timeout=60, stdin=subprocess.DEVNULL, **_QUIET)
            if res.returncode == 0:
                paths = [p for p in res.stdout.decode("utf-8", "replace").split("\n") if p]
    except Exception:
        paths = []
    if paths:
        # git already applied the repository's ignore rules, so a tracked
        # `build/` or `dist/` directory is source; only skip what never is
        out = []
        for p in paths:
            parts = p.split("/")
            if any(part in GIT_SKIP_DIRS for part in parts[:-1]):
                continue
            if lang_of(p):
                out.append(p)
        return out
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")]
        rel_dir = norm_path(os.path.relpath(dirpath, root))
        for fn in filenames:
            if lang_of(fn):
                out.append(fn if rel_dir == "." else f"{rel_dir}/{fn}")
    return out


def _load_jsonc(path: str):
    try:
        text = read_text(path)
    except OSError:
        return None
    try:
        return json.loads(text)
    except ValueError:
        pass
    # strip comments and trailing commas (tsconfig style)
    stripped = scan_js.strip_code(text)
    # strip_code blanks strings too; rebuild by masking comments only
    out = []
    for a, b in zip(text, stripped):
        out.append(a if (b != " " or a == " ") else a)
    # simpler and robust: remove comments with a tolerant regex outside strings
    text2 = re.sub(r'("(?:\\.|[^"\\])*")|//[^\n]*|/\*.*?\*/', lambda m: m.group(1) or "", text, flags=re.S)
    text2 = re.sub(r",(\s*[}\]])", r"\1", text2)
    try:
        return json.loads(text2)
    except ValueError:
        return None


class Index:
    """One repository's index. Thread-safe for one writer plus readers."""

    def __init__(self, root: str, db_path: str, name: str = "", snapshot: bool = False):
        """`snapshot=True` also stores each file's text (compressed) in the
        index, so it keeps answering after the checkout is deleted — used by
        the pod, which does not keep cloned repositories."""
        # "snapshot://name": an index downloaded from a pod; there is no checkout
        self.remote = root.startswith("snapshot://")
        self.root = root.rstrip("/") if self.remote else norm_path(os.path.abspath(root))
        self.db_path = db_path
        self.name = name or os.path.basename(self.root.rstrip("/")) or "repo"
        self._local = threading.local()
        self._write_lock = threading.RLock()
        self.build_state = {"phase": "idle", "done": 0, "total": 0, "error": ""}
        self._gen = 0
        os.makedirs(os.path.dirname(os.path.abspath(db_path)), exist_ok=True)
        try:
            self._open(snapshot)
        except sqlite3.DatabaseError:
            if self.remote:
                raise                   # a downloaded snapshot cannot be rebuilt from here
            self._discard_file()        # not a database, or damaged: it is only a cache
            self._open(snapshot)
        self.snapshot = self.meta("snapshot") == "1"

    def _open(self, snapshot: bool = False):
        conn = self.conn()
        with self._write_lock:
            cur = conn.execute("SELECT name FROM sqlite_master WHERE name='meta'").fetchone()
            version = None
            if cur:
                row = conn.execute("SELECT value FROM meta WHERE key='schema'").fetchone()
                version = row[0] if row else None
            if version != SCHEMA_VERSION:
                if version is not None and self._is_stored_snapshot(conn):
                    try:
                        self._migrate_snapshot(conn)
                    except Exception as e:          # never leave a half-converted index behind
                        sys.stderr.write(f"[intelligraph] snapshot {self.name}: could not convert "
                                         f"from schema {version} ({type(e).__name__}: {e}); it must be rebuilt\n")
                        conn.rollback()
                        self._reset(conn)
                else:
                    self._reset(conn)
            if snapshot and self.meta("snapshot") != "1":
                self.set_meta("snapshot", "1")
                conn.commit()

    def revision(self) -> str:
        """'main @ 1a2b3c4' for what this index reflects, '' when unknown."""
        branch, commit = self.meta("branch") or "", (self.meta("commit") or "")[:7]
        if branch and commit:
            return f"{branch} @ {commit}"
        return branch or (f"detached @ {commit}" if commit else "")

    def age_days(self) -> float | None:
        try:
            return max(0.0, (time.time() - float(self.meta("built_at") or 0)) / 86400)
        except ValueError:
            return None

    def _is_stored_snapshot(self, conn) -> bool:
        """True when this index holds the only copy of its source text (a pod's project after
        the checkout was deleted, or a snapshot downloaded with `sync`)."""
        if not self.remote and os.path.isdir(self.root):
            return False
        try:
            row = conn.execute("SELECT value FROM meta WHERE key='snapshot'").fetchone()
            return bool(row and row[0] == "1" and conn.execute("SELECT 1 FROM blobs LIMIT 1").fetchone())
        except sqlite3.Error:
            return False

    def _migrate_snapshot(self, conn):
        """Rebuild a stored snapshot under the current schema from its own file text.

        A normal index is a cache and is simply dropped when the scanners change. A snapshot
        cannot be: its checkout is gone. So the old tables are set aside, every file is scanned
        again from the stored text, and what other tools contributed (graph layers, summaries,
        path aliases) is carried over."""
        olds = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall()]
        for (name,) in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index' AND sql IS NOT NULL").fetchall():
            conn.execute(f"DROP INDEX IF EXISTS {name}")
        for t in olds:
            conn.execute(f"DROP TABLE IF EXISTS old_{t}")
            conn.execute(f"ALTER TABLE {t} RENAME TO old_{t}")
        conn.commit()
        conn.executescript(_SCHEMA)
        conn.execute("INSERT OR REPLACE INTO meta VALUES('schema', ?)", (SCHEMA_VERSION,))

        def cols(table):
            return [r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()]

        def common(table, skip=()):
            new = cols(table)
            return [c for c in cols("old_" + table) if c in new and c not in skip]

        for k, v in conn.execute("SELECT key, value FROM old_meta").fetchall():
            if k not in ("schema", "config_fingerprint"):
                conn.execute("INSERT OR REPLACE INTO meta VALUES(?, ?)", (k, v))
        self.snapshot = True
        for t in ("aliases", "packages", "notes"):
            if t in olds:
                cs = ",".join(common(t))
                conn.execute(f"INSERT INTO {t}({cs}) SELECT {cs} FROM old_{t}")

        st = self.build_state
        files = conn.execute("SELECT * FROM old_files").fetchall()
        st.update(phase="converting", done=0, total=len(files))
        idmap: dict[int, int] = {}
        scans: dict[int, object] = {}
        fcols = common("files", skip=("id",))
        for i, f in enumerate(files):
            st["done"] = i + 1
            blob = conn.execute("SELECT data FROM old_blobs WHERE file_id=?", (f["id"],)).fetchone()
            if blob is not None and f["mtime"] != LAYER_FILE_MTIME:
                text = zlib.decompress(blob[0]).decode("utf-8", "replace")
                self._scan_file(conn, f["path"], f["mtime"], f["size"], scans, text=text)
            else:
                # known only through a graph layer, or remembered as not worth scanning
                conn.execute(f"INSERT INTO files({','.join(fcols)}) VALUES({','.join('?' * len(fcols))})",
                             [f[c] for c in fcols])
                if f["mtime"] == LAYER_FILE_MTIME:
                    conn.executemany("INSERT INTO fterms VALUES(?, ?)", [
                        (t, conn.execute("SELECT id FROM files WHERE path=?", (f["path"],)).fetchone()[0])
                        for t in set(terms_of(os.path.splitext(f["path"])[0]))])
            row = conn.execute("SELECT id FROM files WHERE path=?", (f["path"],)).fetchone()
            if row:
                idmap[f["id"]] = row[0]
                if blob is not None and f["mtime"] == LAYER_FILE_MTIME:
                    conn.execute("INSERT OR REPLACE INTO blobs VALUES(?, ?)", (row[0], blob[0]))

        if "layer_files" in olds:
            conn.executemany("INSERT INTO layer_files VALUES(?, ?)", [
                (r[0], idmap[r[1]]) for r in conn.execute("SELECT layer, file_id FROM old_layer_files").fetchall()
                if r[1] in idmap])
        if "symbols" in olds and "layer" in cols("old_symbols"):
            scols = common("symbols", skip=("id",))
            term_rows = []
            for r in conn.execute("SELECT s.*, f.path AS _path FROM old_symbols s JOIN old_files f ON f.id = s.file_id"
                                  " WHERE s.layer != 'scan'").fetchall():
                fid = idmap.get(r["file_id"])
                if fid is None:
                    continue
                cur = conn.execute(f"INSERT INTO symbols({','.join(scols)}) VALUES({','.join('?' * len(scols))})",
                                   [fid if c == "file_id" else r[c] for c in scols])
                seen = {t: 3 for t in terms_of(r["name"])}
                for part in (r["parent"] or "", r["doc"] or "", os.path.splitext(r["_path"])[0]):
                    for t in terms_of(part):
                        seen.setdefault(t, 1)
                term_rows.extend((t, cur.lastrowid, w) for t, w in seen.items())
            conn.executemany("INSERT INTO terms VALUES(?,?,?)", term_rows)
        if "refs" in olds and "layer" in cols("old_refs"):
            rcols = common("refs")
            for r in conn.execute("SELECT * FROM old_refs WHERE layer != 'scan'").fetchall():
                fid = idmap.get(r["file_id"])
                if fid is None:
                    continue
                vals = [fid if c == "file_id" else idmap.get(r[c]) if c == "to_file" else r[c] for c in rcols]
                conn.execute(f"INSERT INTO refs({','.join(rcols)}) VALUES({','.join('?' * len(rcols))})", vals)
        if "imports" in olds:
            icols = common("imports")
            for r in conn.execute("SELECT i.* FROM old_imports i JOIN old_files f ON f.id = i.file_id"
                                  " WHERE f.mtime = ?", (LAYER_FILE_MTIME,)).fetchall():
                fid = idmap.get(r["file_id"])
                if fid is None:
                    continue
                vals = [fid if c == "file_id" else idmap.get(r[c]) if c == "target" else r[c] for c in icols]
                conn.execute(f"INSERT INTO imports({','.join(icols)}) VALUES({','.join('?' * len(icols))})", vals)
        for t in olds:
            conn.execute(f"DROP TABLE IF EXISTS old_{t}")

        st.update(phase="resolving")
        self._resolve_imports(conn, None)
        resolver = _ExportResolver(conn)
        st.update(phase="references", done=0, total=len(scans))
        for i, (fid, sc) in enumerate(scans.items()):
            self._extract_refs(conn, fid, sc, resolver)
            st["done"] = i + 1
        self._recount(conn)
        conn.commit()
        st.update(phase="idle")
        try:
            conn.execute("VACUUM")
        except sqlite3.Error:
            pass

    def _discard_file(self):
        self._gen += 1                  # every thread reconnects on its next use
        self.close()
        for suffix in ("", "-wal", "-shm"):
            try:
                os.remove(self.db_path + suffix)
            except OSError:
                pass

    def heal(self) -> bool:
        """Put an index back in working order after its file was deleted, emptied or damaged
        while in use. True when it had to be recreated (it is then empty: build it again)."""
        if self.remote:
            return False
        self._gen += 1
        self.close()
        try:
            conn = self.conn()
            row = conn.execute("SELECT value FROM meta WHERE key='schema'").fetchone()
            if row and row[0] == SCHEMA_VERSION and conn.execute("PRAGMA quick_check").fetchone()[0] == "ok":
                return False
        except sqlite3.DatabaseError:
            pass
        was_snapshot = getattr(self, "snapshot", False)
        self._discard_file()
        self._open(was_snapshot)
        return True

    # ── connections ────────────────────────────────────────────────
    def conn(self) -> sqlite3.Connection:
        c = getattr(self._local, "conn", None)
        if c is not None and getattr(self._local, "gen", -1) != self._gen:
            try:
                c.close()
            except sqlite3.Error:
                pass
            c = None
        if c is None:
            c = sqlite3.connect(self.db_path, timeout=30)
            c.row_factory = sqlite3.Row
            try:
                c.execute("PRAGMA journal_mode=WAL")
                c.execute("PRAGMA synchronous=NORMAL")
            except sqlite3.DatabaseError:
                pass
            self._local.conn = c
            self._local.gen = self._gen
        return c

    def close(self):
        c = getattr(self._local, "conn", None)
        if c is not None:
            try:
                c.close()
            except sqlite3.Error:
                pass
            self._local.conn = None

    def _reset(self, conn):
        for (name,) in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall():
            conn.execute(f"DROP TABLE IF EXISTS {name}")
        conn.executescript(_SCHEMA)
        conn.execute("INSERT OR REPLACE INTO meta VALUES('schema', ?)", (SCHEMA_VERSION,))
        conn.commit()

    def meta(self, key: str, default: str = "") -> str:
        row = self.conn().execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row[0] if row else default

    def set_meta(self, key: str, value: str):
        self.conn().execute("INSERT OR REPLACE INTO meta VALUES(?, ?)", (key, value))

    def is_built(self) -> bool:
        return bool(self.meta("built_at"))

    def abspath(self, rel: str) -> str:
        return f"{self.root}/{rel}"

    # ── build ──────────────────────────────────────────────────────
    def build(self, full: bool = False) -> dict:
        """Scan new/changed files, resolve imports, extract references."""
        t0 = time.time()
        if not os.path.isdir(self.root):
            # checkout gone (snapshot index on a pod): keep what we have
            c = self.conn()
            return {"files": c.execute("SELECT COUNT(*) FROM files").fetchone()[0],
                    "symbols": c.execute("SELECT COUNT(*) FROM symbols").fetchone()[0],
                    "refs": c.execute("SELECT COUNT(*) FROM refs").fetchone()[0],
                    "scanned": 0, "removed": 0, "seconds": 0.0}
        with self._write_lock:
            conn = self.conn()
            if full:
                snap = self.snapshot
                self._reset(conn)
                if snap:
                    self.set_meta("snapshot", "1")
            st = self.build_state
            st.update(phase="listing", done=0, total=0, error="")
            paths = list_source_files(self.root)
            known = {r["path"]: (r["id"], r["mtime"], r["size"])
                     for r in conn.execute("SELECT id, path, mtime, size FROM files")}
            present = set(paths)
            removed = [p for p in known if p not in present and known[p][1] != LAYER_FILE_MTIME]
            for p in removed:
                self._drop_file(conn, known[p][0])
            changed: list[tuple] = []
            for p in paths:
                try:
                    s = os.stat(self.abspath(p))
                except OSError:
                    continue
                if s.st_size > MAX_FILE_BYTES:
                    continue
                k = known.get(p)
                if k and abs(k[1] - s.st_mtime) < 1e-6 and k[2] == s.st_size:
                    continue
                changed.append((p, s.st_mtime, s.st_size))
            st.update(phase="scanning", total=len(changed))
            scans: dict[int, object] = {}
            for i, (p, mtime, size) in enumerate(changed):
                fid = self._scan_file(conn, p, mtime, size, scans)
                st["done"] = i + 1
                if fid is None:
                    continue
            config_changed = self._load_config(conn)
            st.update(phase="resolving")
            if changed or removed or config_changed:
                self._resolve_imports(conn, None if (config_changed or full) else list(scans))
                st.update(phase="references", done=0, total=len(scans))
                targets = scans
                if config_changed and not full:
                    # resolution rules changed: every file's references may differ
                    targets = {}
                    for r in conn.execute("SELECT id, path FROM files").fetchall():
                        sc = scans.get(r["id"]) or self._rescan_code(r["path"])
                        if sc is not None:
                            targets[r["id"]] = sc
                    st["total"] = len(targets)
                resolver = _ExportResolver(conn)
                for i, (fid, sc) in enumerate(targets.items()):
                    self._extract_refs(conn, fid, sc, resolver)
                    st["done"] = i + 1
                st.update(phase="ranking")
                self._recount(conn)
            self.set_meta("built_at", str(time.time()))
            self.set_meta("root", self.root)
            head = git_head(self.root)
            if head:
                self.set_meta("branch", head.get("branch", ""))
                self.set_meta("commit", head.get("commit", ""))
            conn.commit()
            st.update(phase="idle")
        nfiles = self.conn().execute("SELECT COUNT(*) FROM files").fetchone()[0]
        nsyms = self.conn().execute("SELECT COUNT(*) FROM symbols").fetchone()[0]
        nrefs = self.conn().execute("SELECT COUNT(*) FROM refs").fetchone()[0]
        return {"files": nfiles, "symbols": nsyms, "refs": nrefs, "scanned": len(changed),
                "removed": len(removed), "seconds": round(time.time() - t0, 2)}

    def refresh_paths(self, rels: list[str]) -> int:
        """Re-scan specific files if they changed on disk (cheap, used per query
        so line numbers stay correct after the agent edits a file)."""
        if not rels or not os.path.isdir(self.root):
            return 0
        conn = self.conn()
        stale = []
        for rel in set(rels):
            row = conn.execute("SELECT id, mtime, size FROM files WHERE path=?", (rel,)).fetchone()
            try:
                s = os.stat(self.abspath(rel))
            except OSError:
                if row:
                    stale.append((rel, None, None))
                continue
            if row and abs(row["mtime"] - s.st_mtime) < 1e-6 and row["size"] == s.st_size:
                continue
            if s.st_size <= MAX_FILE_BYTES and lang_of(rel):
                stale.append((rel, s.st_mtime, s.st_size))
        if not stale:
            return 0
        if not self._write_lock.acquire(timeout=2):
            return 0
        try:
            scans: dict[int, object] = {}
            for rel, mtime, size in stale:
                if mtime is None:
                    row = conn.execute("SELECT id FROM files WHERE path=?", (rel,)).fetchone()
                    if row:
                        self._drop_file(conn, row["id"])
                    continue
                self._scan_file(conn, rel, mtime, size, scans)
            if scans:
                self._resolve_imports(conn, list(scans))
                resolver = _ExportResolver(conn)
                for fid, sc in scans.items():
                    self._extract_refs(conn, fid, sc, resolver)
            conn.commit()
        finally:
            self._write_lock.release()
        return len(stale)

    def _drop_file(self, conn, fid: int):
        conn.execute("DELETE FROM terms WHERE sym_id IN (SELECT id FROM symbols WHERE file_id=?)", (fid,))
        for table in ("symbols", "exports", "imports", "refs", "fterms", "blobs", "maccess"):
            conn.execute(f"DELETE FROM {table} WHERE file_id=?", (fid,))
        conn.execute("DELETE FROM files WHERE id=?", (fid,))

    def _rescan_code(self, rel: str):
        try:
            text = read_text(self.abspath(rel))
        except OSError:
            return None
        return scan_text(text, lang_of(rel))

    def _scan_file(self, conn, rel: str, mtime: float, size: int, scans: dict, text: str | None = None):
        lang = lang_of(rel)
        if text is None:
            try:
                text = read_text(self.abspath(rel))
            except OSError:
                return None
        skip = "\x00" in text[:2000] or (
            lang not in ("py", "md") and size > 20000 and text.count("\n") < size / 2000)   # binary / minified
        sc = None
        if not skip:
            try:
                sc = scan_text(text, lang)
            except RecursionError:
                skip = True
        row = conn.execute("SELECT id FROM files WHERE path=?", (rel,)).fetchone()
        if skip:
            # remember the file (so it is not re-read on every pass) but index nothing in it
            if row:
                self._drop_file(conn, row["id"])
            conn.execute("INSERT INTO files(path, lang, mtime, size, nlines, role) VALUES(?,?,?,?,0,?)",
                         (rel, lang, mtime, size, ROLE_SIDE))
            return None
        if row:
            fid = row["id"]
            conn.execute("DELETE FROM terms WHERE sym_id IN (SELECT id FROM symbols WHERE file_id=?)", (fid,))
            for table in ("symbols", "exports", "imports", "refs", "fterms"):
                # refs of other sources go too: they describe the old text, and their lines may be off now
                conn.execute(f"DELETE FROM {table} WHERE file_id=?", (fid,))
            conn.execute("UPDATE files SET lang=?, mtime=?, size=?, nlines=?, role=? WHERE id=?",
                         (lang, mtime, size, sc.nlines, file_role(rel), fid))
        else:
            cur = conn.execute("INSERT INTO files(path, lang, mtime, size, nlines, role) VALUES(?,?,?,?,?,?)",
                               (rel, lang, mtime, size, sc.nlines, file_role(rel)))
            fid = cur.lastrowid
        if self.snapshot:
            conn.execute("INSERT OR REPLACE INTO blobs VALUES(?, ?)", (fid, zlib.compress(text.encode("utf-8"), 6)))
        path_terms = set(terms_of(os.path.splitext(rel)[0]))
        conn.executemany("INSERT INTO fterms VALUES(?, ?)", [(t, fid) for t in path_terms])
        term_rows = []
        for s in sc.symbols:
            qname = f"{s.parent}.{s.name}" if s.parent else s.name
            cur = conn.execute(
                "INSERT INTO symbols(file_id, name, lname, qname, kind, line, end, parent, sig, doc, exported)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (fid, s.name, s.name.lower(), qname, s.kind, s.line, s.end, s.parent, s.sig, s.doc,
                 int(s.exported)))
            sid = cur.lastrowid
            seen = {}
            for t in terms_of(s.name):
                seen[t] = 3
            if s.parent:
                for t in terms_of(s.parent):
                    seen.setdefault(t, 1)
            for t in terms_of(s.doc):
                seen.setdefault(t, 1)
            for t in path_terms:
                seen.setdefault(t, 1)
            term_rows.extend((t, sid, w) for t, w in seen.items())
        conn.executemany("INSERT INTO terms VALUES(?,?,?)", term_rows)
        conn.executemany("INSERT INTO exports VALUES(?,?,?)",
                         [(fid, k, v) for k, v in sc.exports.items()])
        imp_rows = []
        for im in sc.imports:
            names = [list(x) for x in im.names]
            if im.default:
                names.append(["default", im.default])
            if im.ns and im.ns != im.default:
                names.append(["*", im.ns])
            elif im.ns and lang == "py":
                names.append(["*", im.ns])
            imp_rows.append((fid, im.line, im.spec, None, json.dumps(names), int(im.reexport), int(im.star),
                             max(im.end, im.line)))
        conn.executemany("INSERT INTO imports VALUES(?,?,?,?,?,?,?,?)", imp_rows)
        scans[fid] = sc
        return fid

    # ── configuration: path aliases and workspace packages ─────────
    def _load_config(self, conn) -> bool:
        aliases, packages = [], []
        try:
            res = subprocess.run(
                ["git", "-c", "core.quotepath=off", "ls-files", "-co", "--exclude-standard",
                 "--", "*package.json", "*tsconfig*.json", "*jsconfig.json"],
                cwd=self.root, capture_output=True, timeout=30, stdin=subprocess.DEVNULL, **_QUIET)
            cfgs = [p for p in res.stdout.decode("utf-8", "replace").split("\n") if p] if res.returncode == 0 else []
        except Exception:
            cfgs = []
        if not cfgs:
            for dirpath, dirnames, filenames in os.walk(self.root):
                dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")]
                rel_dir = norm_path(os.path.relpath(dirpath, self.root))
                depth = 0 if rel_dir == "." else rel_dir.count("/") + 1
                if depth > 5:
                    dirnames[:] = []
                for fn in filenames:
                    if fn == "package.json" or fn == "jsconfig.json" or (fn.startswith("tsconfig") and fn.endswith(".json")):
                        cfgs.append(fn if rel_dir == "." else f"{rel_dir}/{fn}")
        for rel in cfgs:
            parts = rel.split("/")
            if any(p in SKIP_DIRS for p in parts[:-1]):
                continue
            data = _load_jsonc(self.abspath(rel))
            if not isinstance(data, dict):
                continue
            cfg_dir = "/".join(parts[:-1])
            if parts[-1] == "package.json":
                name = data.get("name")
                if isinstance(name, str) and name:
                    packages.append((name, cfg_dir, self._package_entry(data)))
                continue
            co = data.get("compilerOptions")
            if not isinstance(co, dict):
                continue
            base = co.get("baseUrl")
            base_dir = norm_path(os.path.normpath(os.path.join(cfg_dir, base))) if isinstance(base, str) else cfg_dir
            if base_dir in (".", ""):
                base_dir = ""
            if isinstance(base, str):
                aliases.append(("", "", base_dir))       # baseUrl-relative imports
            paths = co.get("paths")
            if isinstance(paths, dict):
                for pattern, targets in paths.items():
                    if isinstance(targets, list):
                        for t in targets:
                            if isinstance(t, str):
                                aliases.append((pattern, t, base_dir))
        aliases = sorted(set(aliases))
        packages = sorted(set(packages))
        fingerprint = json.dumps([aliases, packages])
        if fingerprint == self.meta("config_fingerprint"):
            return False
        conn.execute("DELETE FROM aliases")
        conn.execute("DELETE FROM packages")
        conn.executemany("INSERT INTO aliases VALUES(?,?,?)", aliases)
        conn.executemany("INSERT INTO packages VALUES(?,?,?)", packages)
        self.set_meta("config_fingerprint", fingerprint)
        # tag files with their owning package (longest directory prefix)
        pk = sorted(((d, n) for n, d, _ in packages), key=lambda x: -len(x[0]))
        for r in conn.execute("SELECT id, path FROM files").fetchall():
            owner = ""
            for d, n in pk:
                if not d or r["path"].startswith(d + "/"):
                    owner = n
                    break
            conn.execute("UPDATE files SET pkg=? WHERE id=?", (owner, r["id"]))
        return True

    @staticmethod
    def _package_entry(data: dict) -> str:
        cands = []
        exp = data.get("exports")
        if isinstance(exp, str):
            cands.append(exp)
        elif isinstance(exp, dict):
            dot = exp.get(".", exp)
            stack = [dot]
            while stack:
                v = stack.pop(0)
                if isinstance(v, str):
                    cands.append(v)
                elif isinstance(v, dict):
                    for key in ("source", "development", "types", "import", "default", "require"):
                        if key in v:
                            stack.append(v[key])
                    stack.extend(x for k, x in v.items() if k not in
                                 ("source", "development", "types", "import", "default", "require")
                                 and isinstance(x, (str, dict)) and not k.startswith("./"))
        for key in ("source", "module", "main", "types", "typings"):
            v = data.get(key)
            if isinstance(v, str):
                cands.append(v)
        return json.dumps([c.lstrip("./") for c in cands][:8])

    # ── import resolution ──────────────────────────────────────────
    def _resolve_imports(self, conn, file_ids):
        files = {r["path"]: r["id"] for r in conn.execute("SELECT id, path FROM files")}
        resolver = SpecResolver(conn, files)
        if file_ids is None:
            rows = conn.execute(
                "SELECT i.rowid AS rid, i.spec, f.path, f.lang FROM imports i JOIN files f ON f.id=i.file_id").fetchall()
        else:
            rows = []
            for chunk in _chunks(list(file_ids), 500):
                q = ",".join("?" * len(chunk))
                rows.extend(conn.execute(
                    f"SELECT i.rowid AS rid, i.spec, f.path, f.lang FROM imports i JOIN files f ON f.id=i.file_id"
                    f" WHERE i.file_id IN ({q})", chunk).fetchall())
        updates = []
        for r in rows:
            target = resolver.resolve(r["path"], r["spec"], r["lang"])
            updates.append((target, r["rid"]))
        conn.executemany("UPDATE imports SET target=? WHERE rowid=?", updates)

    # ── reference extraction ───────────────────────────────────────
    def _extract_refs(self, conn, fid: int, sc, resolver: "_ExportResolver"):
        conn.execute("DELETE FROM refs WHERE file_id=? AND layer='scan'", (fid,))
        lang = sc.lang
        if lang == "md":
            return
        is_py = lang == "py"
        scope: dict[str, tuple] = {}      # local name -> (file_id, qname)
        ns_scope: dict[str, int] = {}     # namespace local -> file id
        import_lines: dict[int, None] = {}
        reexports: list = []
        for r in conn.execute("SELECT line, end, target, names, reexport FROM imports WHERE file_id=?", (fid,)).fetchall():
            for ln in range(r["line"], (r["end"] or r["line"]) + 1):
                import_lines[ln] = None
            target = r["target"]
            if target is not None and r["reexport"]:
                # `export { X } from "./x"`: the line has to change when X is renamed or removed, so it is a use
                for imported, _local in json.loads(r["names"]):
                    hit = resolver.resolve(target, imported) if imported not in ("*", "default") else None
                    if hit and hit[1] not in ("*", ""):
                        reexports.append((fid, r["line"], "", hit[0], hit[1], "", "reexport", 0))
            if target is None or r["reexport"]:
                continue
            for imported, local in json.loads(r["names"]):
                if imported == "*":
                    ns_scope[local] = target
                    continue
                hit = resolver.resolve(target, imported)
                if hit:
                    if hit[1] == "*":
                        ns_scope[local] = hit[0]
                    else:
                        scope[local] = hit
                elif is_py:
                    sub = resolver.py_submodule(target, imported)
                    if sub:
                        ns_scope[local] = sub
                    else:
                        scope[local] = (target, "")
                else:
                    scope[local] = (target, "")
        # same-file declarations
        own = [s for s in sc.symbols]
        top_names = {}
        for s in own:
            if not s.parent:
                top_names.setdefault(s.name, s)
                scope.setdefault(s.name, (fid, s.name))
        # which symbol owns each line (innermost wins)
        owner = [""] * (sc.nlines + 2)
        for s in sorted(own, key=lambda s: -(s.end - s.line)):
            q = f"{s.parent}.{s.name}" if s.parent else s.name
            if s.kind in ("prop", "member"):
                continue
            for ln in range(s.line, min(s.end, sc.nlines) + 1):
                owner[ln] = q
        decl_lines = {(s.line, s.name) for s in own}
        members_by_parent: dict[str, set] = {}
        for s in own:
            if s.parent:
                members_by_parent.setdefault(s.parent, set()).add(s.name)

        code = sc.code
        code_lines = None
        rows = list(reexports)
        # which member names this file accesses (`x.name`, `x?.name`): lets a
        # method's usages be found in files that never import its class
        accessed = {m.group(1).lstrip("#") for m in (_PY_ACCESS if is_py else _JS_ACCESS).finditer(code)}
        conn.execute("DELETE FROM maccess WHERE file_id=?", (fid,))
        conn.executemany("INSERT INTO maccess VALUES(?, ?)", [(n, fid) for n in accessed if len(n) > 1])
        names = [n for n in list(scope) + list(ns_scope) if n and n != "default"]
        if names:
            pat = re.compile(r"(?<![\w$])(?:" + "|".join(re.escape(n) for n in sorted(set(names), key=len, reverse=True))
                             + r")(?![\w$])")
            line_starts = sc.line_starts
            code_lines = code.split("\n")
            for m in pat.finditer(code):
                start = m.start()
                if start and code[start - 1] == ".":
                    if is_py or not (start >= 3 and code[start - 3:start] == "..."):
                        continue
                name = m.group(0)
                line = bisect_right(line_starts, start)
                if (line, name) in decl_lines and name in top_names and top_names[name].line == line:
                    continue
                col = start - line_starts[line - 1]
                text = code_lines[line - 1]
                before = text[:col]
                after = text[col + len(name):]
                member = ""
                if name in ns_scope:
                    cur, rest, done = ns_scope[name], after, False
                    for _ in range(5):
                        mm = re.match(r"\s*\.\s*([A-Za-z_$][\w$]*)", rest)
                        if not mm:
                            if line not in import_lines:
                                rows.append((fid, line, owner[line], cur, "", "", "ref", 0))
                            done = True
                            break
                        hit = resolver.resolve(cur, mm.group(1))
                        if hit and hit[1] != "*":
                            to_file, to_name = hit
                            after = rest[mm.end():]
                            break
                        nxt = hit[0] if hit else (resolver.py_submodule(cur, mm.group(1)) if is_py else None)
                        if nxt is None:
                            rows.append((fid, line, owner[line], cur, "", mm.group(1), "member", 0))
                            done = True
                            break
                        cur, rest = nxt, rest[mm.end():]
                    else:
                        done = True
                    if done:
                        continue
                else:
                    to_file, to_name = scope[name]
                    mm = re.match(r"\s*\??\.\s*([A-Za-z_$][\w$]*)", after)
                    if mm:
                        member = mm.group(1)
                if line in import_lines:
                    kind = "import"
                else:
                    kind = _classify(before, after, lang, member)
                flags = 1 if (kind != "import" and _EXHAUSTIVE_BEFORE.search(before)) else 0
                rows.append((fid, line, owner[line], to_file, to_name, member, kind, flags))
        # this.x / self.x inside classes
        if members_by_parent:
            self_pat = re.compile(r"\b(?:self|cls)\.([A-Za-z_]\w*)" if is_py else r"\bthis\.([A-Za-z_$#][\w$]*)")
            line_starts = sc.line_starts
            class_ranges = [(s.line, s.end, s.name) for s in own if s.kind == "class"]
            for m in self_pat.finditer(code):
                line = bisect_right(line_starts, m.start())
                cls = ""
                for a, b, n in class_ranges:
                    if a <= line <= b:
                        cls = n
                if not cls:
                    continue
                mname = m.group(1).lstrip("#")
                if mname not in members_by_parent.get(cls, ()):
                    continue
                q = f"{cls}.{mname}"
                if owner[line] == q and (line, mname) in decl_lines:
                    continue
                after = code[m.end():m.end() + 2].lstrip()
                rows.append((fid, line, owner[line], fid, q, "", "call" if after.startswith("(") else "ref", 0))
        if rows:
            conn.executemany(
                "INSERT INTO refs(file_id, line, from_name, to_file, to_name, member, kind, flags)"
                " VALUES(?,?,?,?,?,?,?,?)", rows)

    def _recount(self, conn):
        conn.execute("UPDATE symbols SET nrefs=0, nfiles=0")
        # two plain statements instead of UPDATE ... FROM, which SQLite only has since 3.33
        # (the system Python of older enterprise Linux ships 3.26)
        counted = conn.execute(
            "SELECT COUNT(*), COUNT(DISTINCT file_id), to_file, to_name FROM refs"
            " WHERE kind != 'import' GROUP BY to_file, to_name").fetchall()
        conn.executemany("UPDATE symbols SET nrefs=?, nfiles=? WHERE file_id=? AND qname=?",
                         [tuple(r) for r in counted])

    # ── read helpers used by the query layer ───────────────────────
    def file_row(self, rel: str):
        return self.conn().execute("SELECT * FROM files WHERE path=?", (rel,)).fetchone()

    def text(self, rel: str) -> str:
        """Current text of a file: from disk, else from the snapshot."""
        try:
            return read_text(self.abspath(rel))
        except OSError:
            if not self.snapshot:
                raise
        row = self.conn().execute(
            "SELECT b.data FROM blobs b JOIN files f ON f.id = b.file_id WHERE f.path=?", (rel,)).fetchone()
        if row is None:
            raise FileNotFoundError(rel)
        return zlib.decompress(row[0]).decode("utf-8", "replace")

    def read_lines(self, rel: str, start: int, end: int) -> list[str]:
        """Source lines [start, end] (1-based, inclusive), read fresh."""
        try:
            text = self.text(rel)
        except OSError:
            return []
        lines = text.split("\n")
        return lines[max(0, start - 1):end]


def _chunks(seq, n):
    for i in range(0, len(seq), n):
        yield seq[i:i + n]


_JS_ACCESS = re.compile(r"(?<![.\d])\.\s*([A-Za-z_$#][\w$]*)")
_PY_ACCESS = re.compile(r"(?<![.\d])\.([A-Za-z_]\w*)")


def _classify(before: str, after: str, lang: str, member: str) -> str:
    b = before.rstrip()
    a = after.lstrip()
    if b.endswith("new"):
        return "new"
    if lang == "py":
        if re.search(r"class\s+\w+\([^)]*$", b):
            return "extends"
    elif b.endswith(("extends", "implements")):
        return "extends" if re.search(r"\b(?:class|interface)\b", b) else "type"
    if b.endswith("<") or b.endswith("</"):
        if lang in ("tsx", "jsx") and (b.endswith("</") or not re.search(r"[\w$>\])]\s*<$", b)):
            return "jsx"
        return "type"
    if a.startswith("(") or re.match(r"<[^<>()]*>\s*\(", a):
        return "call"
    if member:
        return "member"
    if lang != "py" and _TYPE_BEFORE.search(b) and not b.endswith(("=>",)):
        if b.endswith((",", "<")) and not re.search(r"<[^>]*$", b):
            return "ref"
        return "type"
    return "ref"


class SpecResolver:
    """Maps an import specifier to a file id of this repository (or None)."""

    def __init__(self, conn, files: dict):
        self.files = files
        self.lower = {p.lower(): i for p, i in files.items()}
        self.aliases = []
        self.base_dirs = []
        for r in conn.execute("SELECT pattern, target, base FROM aliases").fetchall():
            if not r["pattern"]:
                self.base_dirs.append(r["base"])
                continue
            pat, tgt = r["pattern"], r["target"]
            star = pat.find("*")
            prefix = pat if star < 0 else pat[:star]
            suffix = "" if star < 0 else pat[star + 1:]
            self.aliases.append((prefix, suffix, star >= 0, tgt, r["base"]))
        self.aliases.sort(key=lambda a: -len(a[0]))
        # aliases and baseUrls belong to the tsconfig that declares them: `~/x` means a
        # different directory in every package of a monorepo
        self._bases = sorted({a[4] for a in self.aliases} | set(self.base_dirs), key=len, reverse=True)
        self._scope_cache: dict = {}
        self.packages = []
        for r in conn.execute("SELECT name, dir, entry FROM packages").fetchall():
            self.packages.append((r["name"], r["dir"], json.loads(r["entry"] or "[]")))
        self.packages.sort(key=lambda p: -len(p[0]))
        self.py_suffix: dict[str, list] = {}
        for p, i in files.items():
            if p.endswith((".py", ".pyi")):
                mod = p.rsplit(".", 1)[0]
                if mod.endswith("/__init__"):
                    mod = mod[: -len("/__init__")]
                parts = mod.split("/")
                for k in range(len(parts)):
                    self.py_suffix.setdefault(".".join(parts[k:]), []).append((p, i))
        self._cache: dict = {}

    def _try(self, base: str):
        base = norm_path(os.path.normpath(base)) if base else base
        if base.startswith("../") or base == "..":
            return None
        files = self.files
        hit = files.get(base)
        if hit is not None:
            return hit
        stem = base
        for ext in (".js", ".jsx", ".mjs", ".cjs"):
            if base.endswith(ext):
                stem = base[: -len(ext)]
                break
        for ext in JS_EXTS:
            hit = files.get(stem + ext)
            if hit is not None:
                return hit
        for ext in JS_EXTS:
            hit = files.get(f"{base}/index{ext}")
            if hit is not None:
                return hit
        return None

    def resolve(self, from_path: str, spec: str, lang: str):
        if lang == "py":
            return self._resolve_py(from_path, spec)
        from_dir = from_path.rsplit("/", 1)[0] if "/" in from_path else ""
        if spec.startswith("."):
            return self._try(os.path.join(from_dir, spec) if from_dir else spec)
        scope = self._scope_cache.get(from_dir)
        if scope is None:
            # the config directories that contain the importing file, nearest first
            scope = tuple(b for b in self._bases if not b or from_dir == b or from_dir.startswith(b + "/"))
            self._scope_cache[from_dir] = scope
        key = (scope, spec)
        if key in self._cache:
            return self._cache[key]
        hit = None
        for own in scope:
            for prefix, suffix, has_star, target, base in self.aliases:
                if base != own:
                    continue
                if has_star:
                    if spec.startswith(prefix) and spec.endswith(suffix) and len(spec) >= len(prefix) + len(suffix):
                        mid = spec[len(prefix): len(spec) - len(suffix) if suffix else None]
                        hit = self._try(os.path.join(base, target.replace("*", mid)))
                elif spec == prefix:
                    hit = self._try(os.path.join(base, target))
                if hit is not None:
                    break
            if hit is not None:
                break
        if hit is None:
            for name, pdir, entries in self.packages:
                if spec == name:
                    for e in entries:
                        hit = self._try(os.path.join(pdir, e))
                        if hit is None and (e.startswith("dist/") or e.startswith("lib/") or e.startswith("build/")):
                            sub = e.split("/", 1)[1]
                            sub = re.sub(r"\.(d\.ts|[cm]?js)$", "", sub)
                            hit = self._try(os.path.join(pdir, "src", sub))
                        if hit is not None:
                            break
                    if hit is None:
                        for cand in ("src/index", "index", "src/main", "lib/index", "src/public-api"):
                            hit = self._try(os.path.join(pdir, cand))
                            if hit is not None:
                                break
                    break
                if spec.startswith(name + "/"):
                    sub = spec[len(name) + 1:]
                    hit = self._try(os.path.join(pdir, sub)) or self._try(os.path.join(pdir, "src", sub))
                    break
        if hit is None:
            for base in scope:
                if base in self.base_dirs:
                    hit = self._try(os.path.join(base, spec) if base else spec)
                    if hit is not None:
                        break
        self._cache[key] = hit
        return hit

    def _resolve_py(self, from_path: str, spec: str):
        if spec.startswith("."):
            dots = len(spec) - len(spec.lstrip("."))
            rest = spec[dots:]
            parts = from_path.split("/")[:-1]
            if dots > 1:
                parts = parts[: len(parts) - (dots - 1)] if dots - 1 <= len(parts) else []
            base = "/".join(parts + (rest.split(".") if rest else []))
            for cand in (f"{base}.py", f"{base}/__init__.py", f"{base}.pyi"):
                hit = self.files.get(cand)
                if hit is not None:
                    return hit
            return None
        cands = self.py_suffix.get(spec)
        if not cands:
            return None
        # An absolute import names a top-level package: the directory that
        # holds it must be an import root (not itself a package), or the
        # importing script's own directory.
        from_dir = from_path.rsplit("/", 1)[0] if "/" in from_path else ""
        fparts = from_path.split("/")
        depth = spec.count(".") + 1
        best, best_key = None, None
        for p, i in cands:
            mod = p.rsplit(".", 1)[0]
            if mod.endswith("/__init__"):
                mod = mod[: -len("/__init__")]
            mparts = mod.split("/")
            prefix = "/".join(mparts[: len(mparts) - depth])
            if prefix == from_dir:
                rank = 0
            elif prefix and f"{prefix}/__init__.py" in self.files:
                continue
            else:
                rank = 1 if prefix in ("", "src", "lib", "python") else 2
            common = 0
            for a, b in zip(mparts, fparts):
                if a != b:
                    break
                common += 1
            key = (rank, -common, len(prefix))
            if best_key is None or key < best_key:
                best, best_key = i, key
        return best


class _ExportResolver:
    """Follows export tables and re-export chains: (file, exported name) ->
    (file, qualified name of the declaration)."""

    def __init__(self, conn):
        self.conn = conn
        self._exports: dict[int, dict] = {}
        self._reexports: dict[int, list] = {}
        self._imports: dict[int, dict] = {}
        self._syms: dict[int, set] = {}
        self._cache: dict = {}
        self._paths: dict = {}
        self._by_path: dict | None = None

    def _load(self, fid: int):
        if fid in self._exports:
            return
        c = self.conn
        self._exports[fid] = {r["name"]: r["local"] for r in
                              c.execute("SELECT name, local FROM exports WHERE file_id=?", (fid,))}
        re_list, imp_map = [], {}
        for r in c.execute("SELECT target, names, reexport, star FROM imports WHERE file_id=? AND target IS NOT NULL",
                           (fid,)):
            names = json.loads(r["names"])
            if r["reexport"]:
                re_list.append((r["target"], names, bool(r["star"])))
            else:
                for imported, local in names:
                    imp_map[local] = (r["target"], imported)
        self._reexports[fid] = re_list
        self._imports[fid] = imp_map
        self._syms[fid] = {r["qname"] for r in
                           c.execute("SELECT qname FROM symbols WHERE file_id=? AND parent=''", (fid,))}

    def resolve(self, fid: int, name: str, _depth: int = 0):
        key = (fid, name)
        if key in self._cache:
            return self._cache[key]
        if _depth > 8:
            return None
        self._cache[key] = None      # cycle guard
        self._load(fid)
        result = None
        local = self._exports[fid].get(name)
        if local is not None:
            if local in self._syms[fid]:
                result = (fid, local)
            elif local in self._imports[fid]:
                tgt, imported = self._imports[fid][local]
                result = (tgt, "*") if imported == "*" else self.resolve(tgt, imported, _depth + 1)
        if result is None and name in self._syms[fid] and name != "default":
            result = (fid, name)       # python modules, CommonJS, loose exports
        if result is None:
            for tgt, names, star in self._reexports[fid]:
                for imported, exported in names:
                    if exported == name:
                        result = (tgt, "*") if imported == "*" else self.resolve(tgt, imported, _depth + 1)
                        break
                if result:
                    break
        if result is None:
            # python: `from .x import name` re-exported implicitly by a package __init__
            imp = self._imports[fid].get(name)
            if imp and imp[1] != "*":
                result = self.resolve(imp[0], imp[1], _depth + 1)
        if result is None:
            for tgt, names, star in self._reexports[fid]:
                if star:
                    result = self.resolve(tgt, name, _depth + 1)
                    if result:
                        break
        self._cache[key] = result
        return result

    def py_submodule(self, pkg_fid: int, name: str):
        """`from pkg import mod` where mod is a module file next to pkg/__init__.py."""
        if self._by_path is None:
            self._by_path = {r["path"]: r["id"] for r in self.conn.execute("SELECT id, path FROM files")}
            self._paths = {i: p for p, i in self._by_path.items()}
        p = self._paths.get(pkg_fid, "")
        if not p.endswith("__init__.py"):
            return None
        base = p[: -len("__init__.py")]
        return self._by_path.get(f"{base}{name}.py") or self._by_path.get(f"{base}{name}/__init__.py")
