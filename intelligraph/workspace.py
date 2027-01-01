"""A workspace: the set of repositories one server (or CLI call) answers for.

Repositories come from, in order:
  1. the project the agent is working in (git root of the working directory),
  2. `.intelligraph.json` in that project (`{"repos": ["../shared-lib", ...]}`),
  3. `INTELLIGRAPH_REPOS` (paths separated by the OS path separator),
  4. explicit `--repo` arguments,
  5. snapshots: indexes built elsewhere (a pod) and downloaded with
     `intelligraph sync` — `{"snapshots": ["~/.intelligraph/remote/api.db"]}`.
     They carry the source text, so repositories that are not checked out on
     this machine can still be searched and read through the tools.

Indexes live under `~/.intelligraph/index/` (override with INTELLIGRAPH_HOME),
never inside the repositories themselves.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import threading
import time

from .index import Index
from .query import Engine
from .textutil import norm_path

CONFIG_NAME = ".intelligraph.json"
STALE_AFTER_S = 20.0      # large repositories: background re-check interval
FRESH_S = 1.5             # do not re-check more often than this
SYNC_BUDGET_S = 0.35      # re-check inline when the previous check was this cheap
INLINE_WAIT_S = 8.0       # an inline re-check that turns out to be big (branch switch) stops blocking after this


def home_dir() -> str:
    return os.environ.get("INTELLIGRAPH_HOME") or os.path.join(os.path.expanduser("~"), ".intelligraph")


def log(msg: str):
    """Diagnostics go to stderr and a log file — never to stdout, which the
    MCP transport owns."""
    line = f"[intelligraph {time.strftime('%H:%M:%S')}] {msg}"
    try:
        print(line, file=sys.stderr, flush=True)
    except Exception:
        pass
    try:
        d = os.path.join(home_dir(), "logs")
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, "server.log")
        if os.path.exists(path) and os.path.getsize(path) > 2_000_000:
            os.replace(path, path + ".1")
        with open(path, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def _ago(days: float) -> str:
    if days < 1 / 24:
        return "just now"
    if days < 1:
        return f"{int(days * 24)} h ago"
    return f"{int(days)} day{'s' if int(days) != 1 else ''} ago"


def find_project_root(start: str) -> str:
    """Nearest ancestor holding `.intelligraph.json` or `.git`; else `start`."""
    cur = os.path.abspath(start)
    first_git = None
    while True:
        if os.path.exists(os.path.join(cur, CONFIG_NAME)):
            return cur
        if first_git is None and os.path.exists(os.path.join(cur, ".git")):
            first_git = cur
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    return first_git or os.path.abspath(start)


def load_config(root: str) -> dict:
    path = os.path.join(root, CONFIG_NAME)
    try:
        with open(path, encoding="utf-8-sig") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def index_path(root: str) -> str:
    root = norm_path(os.path.abspath(root))
    digest = hashlib.sha1(root.lower().encode("utf-8")).hexdigest()[:10]
    base = "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in os.path.basename(root.rstrip("/")) or "repo")
    return os.path.join(home_dir(), "index", f"{base}-{digest}.db")


class Workspace:
    def __init__(self, cwd: str | None = None, extra_repos: list[str] | None = None, use_config: bool = True):
        self.cwd = os.path.abspath(cwd or os.getcwd())
        self.primary_root = find_project_root(self.cwd)
        self.config = load_config(self.primary_root) if use_config else {}
        self.indexes: list[Index] = []
        self.missing: list[str] = []
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._last_check = 0.0
        self._last_cost = 0.0
        self._changed = False
        self._ready = threading.Event()
        seen = set()

        def add(path: str, name: str = ""):
            if not path:
                return
            full = path if os.path.isabs(path) else os.path.join(self.primary_root, path)
            full = norm_path(os.path.abspath(os.path.expanduser(full)))
            key = full.lower()
            if key in seen:
                return
            if not os.path.isdir(full):
                self.missing.append(full)
                return
            seen.add(key)
            used = {i.name for i in self.indexes}
            nm = name or os.path.basename(full.rstrip("/")) or "repo"
            base, k = nm, 2
            while nm in used:
                nm, k = f"{base}-{k}", k + 1
            self.indexes.append(Index(full, index_path(full), nm))

        add(self.primary_root, str(self.config.get("name") or ""))
        for entry in self.config.get("repos") or []:
            if isinstance(entry, str):
                add(entry)
            elif isinstance(entry, dict):
                add(str(entry.get("path") or ""), str(entry.get("name") or ""))
        for p in (os.environ.get("INTELLIGRAPH_REPOS") or "").split(os.pathsep):
            add(p.strip())
        for p in extra_repos or []:
            add(p)
        for entry in self.config.get("snapshots") or []:
            path = entry if isinstance(entry, str) else str((entry or {}).get("path") or "")
            name = "" if isinstance(entry, str) else str(entry.get("name") or "")
            if not path:
                continue
            full = path if os.path.isabs(os.path.expanduser(path)) else os.path.join(self.primary_root, path)
            full = os.path.abspath(os.path.expanduser(full))
            if not os.path.isfile(full):
                self.missing.append(norm_path(full))
                continue
            nm = name or os.path.splitext(os.path.basename(full))[0]
            used = {i.name for i in self.indexes}
            base, k = nm, 2
            while nm in used:
                nm, k = f"{base}-{k}", k + 1
            try:
                self.indexes.append(Index(f"snapshot://{nm}", full, nm))
            except Exception as e:      # a damaged download must not stop the server
                log(f"snapshot {full} skipped: {type(e).__name__}: {e}")
                self.missing.append(norm_path(full))
        self.engine = Engine(self.indexes, primary=self.indexes[0] if self.indexes else None)

    # ── building ───────────────────────────────────────────────────
    def build(self, full: bool = False, layers: bool = True) -> list[dict]:
        """Synchronous build of every repository (CLI use)."""
        out = []
        for idx in self.indexes:
            out.append(self._build_one(idx, full, layers))
        self._last_check = time.time()
        self._ready.set()
        return out

    def _build_one(self, idx: Index, full: bool = False, layers: bool = True) -> dict:
        stats = {"repo": idx.name, "root": idx.root}
        try:
            stats.update(idx.build(full=full))
            if layers:
                from . import sources as _sources
                stats["layers"] = _sources.ingest_all(idx)
            if stats.get("scanned") or stats.get("removed") or not idx.meta("harvested"):
                from .docs import harvest_summaries
                harvest_summaries(idx)
                idx.set_meta("harvested", "1")
                idx.conn().commit()
        except Exception as e:  # a broken repo must not take the others down
            idx.build_state.update(phase="idle", error=f"{type(e).__name__}: {e}")
            stats["error"] = f"{type(e).__name__}: {e}"
            log(f"build failed for {idx.name}: {type(e).__name__}: {e}")
        return stats

    def build_async(self):
        """Start (or re-start) an incremental build in the background."""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._last_check = time.time()

            def run():
                t0 = time.time()
                changed = False
                for idx in self.indexes:
                    st = self._build_one(idx)
                    changed = changed or bool(st.get("scanned") or st.get("removed"))
                    if st.get("scanned") or st.get("error"):
                        log(f"indexed {st}")
                self._changed = changed
                self._ready.set()
                self._last_cost = time.time() - t0
                self._last_check = time.time()
                if time.time() - t0 > 1:
                    log(f"build pass took {time.time() - t0:.1f}s")

            self._thread = threading.Thread(target=run, name="intelligraph-build", daemon=True)
            self._thread.start()

    def wait_ready(self, timeout: float) -> bool:
        """Block until the first build pass has finished (or timeout)."""
        return self._ready.wait(timeout)

    def building(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def touch(self) -> bool:
        """Called before each query: re-check for changed files when the last
        check is older than a few seconds. Returns True when it scanned just now."""
        if not self._ready.is_set() or self.building():
            return False
        age = time.time() - self._last_check
        if age < FRESH_S:
            return False
        if self._last_cost <= SYNC_BUDGET_S:
            # small enough to re-check inline: results are exact for this call
            self._scan_all()
            return True
        if age > STALE_AFTER_S:
            self.build_async()
        return False

    def _scan_all(self) -> bool:
        """One pass over every repository, waited for up to INLINE_WAIT_S. Usually a few
        milliseconds; after a branch switch it can be a full re-index, and then the pass carries
        on in the background while this call answers from the last complete state (the engine
        adds a note saying so)."""
        t0 = time.time()
        self._changed = False
        self.build_async()
        th = self._thread
        if th is not None:
            th.join(INLINE_WAIT_S)
            if th.is_alive():
                self._last_cost = time.time() - t0
                return False
        return self._changed

    def rebuild_from_scratch(self, wait: float):
        """After an index had to be recreated: build again as on a cold start."""
        th = self._thread
        if th is not None and th.is_alive():
            th.join(wait)
        self._ready.clear()
        self.build_async()
        self._ready.wait(wait)

    def recheck_now(self) -> bool:
        """Scan for added, changed and removed files right now. True when something changed.

        `touch` skips the scan when one ran moments ago, so a file created just before a query
        would be missed; the tools call this when a lookup comes back empty."""
        if not self._ready.is_set() or self.building():
            return False
        return self._scan_all()

    def status(self) -> str:
        lines = []
        for idx in self.indexes:
            c = idx.conn()
            nf = c.execute("SELECT COUNT(*) FROM files").fetchone()[0]
            ns = c.execute("SELECT COUNT(*) FROM symbols").fetchone()[0]
            nr = c.execute("SELECT COUNT(*) FROM refs").fetchone()[0]
            st = idx.build_state
            state = "ready" if st["phase"] == "idle" and idx.is_built() else st["phase"]
            if st.get("error"):
                state = "error: " + st["error"]
            layers = idx.meta("layers") or "scan"
            rev = idx.revision()
            where = f"{idx.root} ({rev})" if rev else idx.root
            lines.append(f"{idx.name}: {where} — {nf} files, {ns} symbols, {nr} references [{state}; layers: {layers}]")
            if layers != "scan":
                from . import sources as _sources
                lines.extend(f"  + {line}" for line in _sources.report(idx))
            if idx.remote:
                age = idx.age_days()
                src = idx.meta("pod") or ""
                note = f"  snapshot built {_ago(age)}" if age is not None else "  snapshot"
                if src:
                    note += f", from {src} project {idx.meta('pod_project') or '?'}"
                lines.append(note + " — refresh with: intelligraph sync")
        for m in self.missing:
            lines.append(f"missing: {m} (listed in the configuration but not found)")
        return "\n".join(lines) or "no repositories"
