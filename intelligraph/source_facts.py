"""Facts files: the way to connect a tool nobody has written a source for.

Any tool that knows something about the code - another graph, a type checker, a coverage report,
a script of your own - can be connected without writing Python: let it write a JSON file and put
it in `<repository>/.intelligraph/facts/` (or in the index's `.layers/facts/` folder). The file is
data only; nothing in it is ever run.

    {
      "source":  "sonar",                   short name; every fact is stored under it
      "commit":  "a9d6ae8c",                optional: the commit the facts were made at
      "symbols": [ {"path": "svc/Job.java", "name": "run", "kind": "method", "parent": "Job",
                    "line": 40, "end": 71, "signature": "void run(Config c)", "doc": "..."} ],
      "usages":  [ {"path": "web/src/api.ts", "line": 12, "in": "loadJobs",
                    "target_path": "svc/Job.java", "target": "Job.run", "kind": "call"} ],
      "notes":   [ {"about": "svc", "kind": "area", "text": "Billing jobs: Job, Scheduler"} ]
    }

Every list is optional. Paths are relative to the repository. A usage whose target is not a known
symbol is counted as unresolved and left out, and a usage the index already has is not stored twice.
"""
from __future__ import annotations

import json
import os
import re

from .index import Index
from .sources import RESERVED, Facts, Source, _REGISTRY, clear_facts, counts, layer_dir, register

NAME = "facts"
FOLDER = ".intelligraph/facts"
MAX_BYTES = 64 * 1024 * 1024
_NAME_OK = re.compile(r"^[a-z][a-z0-9_-]{0,23}$")
_KINDS = {"call", "ref", "new", "type", "extends", "implements", "template", "test", "import"}
_LANG = {".java": "java", ".go": "go", ".rs": "rust", ".kt": "kotlin", ".cs": "csharp", ".rb": "ruby", ".php": "php",
         ".swift": "swift", ".scala": "scala", ".c": "c", ".h": "c", ".cpp": "cpp", ".hpp": "cpp", ".html": "html",
         ".vue": "vue", ".svelte": "svelte", ".sql": "sql", ".sh": "shell", ".ts": "ts", ".tsx": "tsx", ".js": "js",
         ".jsx": "jsx", ".py": "py"}


def facts_files(idx: Index) -> list:
    out = []
    for base in (os.path.join(idx.root, *FOLDER.split("/")), os.path.join(layer_dir(idx), "facts")):
        try:
            names = sorted(os.listdir(base))
        except OSError:
            continue
        out.extend(os.path.join(base, n) for n in names if n.endswith(".json"))
    return out


class FactsFiles(Source):
    name = NAME
    title = "facts files"
    provides = ("symbols", "usages", "notes")
    order = 60

    def summary(self, stats: dict) -> str:
        text = counts(stats, ("files", "file"), ("symbols", "symbol"), ("usages", "usage"), ("notes", "note"))
        if stats.get("sources"):
            text = f"from {', '.join(stats['sources'])}: {text}"
        if stats.get("skipped"):
            text += f"; skipped {'; '.join(stats['skipped'])}"
        return text

    def locate(self, idx: Index) -> str:
        files = facts_files(idx)
        return os.path.dirname(files[0]) if files else ""

    def signature(self, idx: Index, where: str) -> str:
        parts = []
        for p in facts_files(idx):
            try:
                s = os.stat(p)
                parts.append(f"{p}:{s.st_mtime_ns}:{s.st_size}")
            except OSError:
                pass
        return "|".join(parts)

    def clear(self, idx: Index):
        for layer in filter(None, (idx.meta("facts_layers") or "").split(",")):
            clear_facts(idx, layer)
        idx.set_meta("facts_layers", "")

    def ingest(self, idx: Index, where: str) -> dict:
        with idx._write_lock:
            self.clear(idx)
            idx.conn().commit()
            total = {"files": 0, "symbols": 0, "usages": 0, "notes": 0, "already_known": 0, "unresolved": 0}
            read, skipped, commits = [], [], set()
            for path in facts_files(idx):
                base = os.path.basename(path)
                name = ""
                try:
                    if os.path.getsize(path) > MAX_BYTES:
                        raise ValueError("larger than 64 MB")
                    with open(path, encoding="utf-8") as f:
                        data = json.load(f)
                    if not isinstance(data, dict):
                        raise ValueError("not a JSON object")
                    wanted = str(data.get("source") or os.path.splitext(base)[0]).lower()
                    if not _NAME_OK.match(wanted) or wanted in RESERVED or wanted in _REGISTRY or wanted in read:
                        raise ValueError(f"source name {wanted[:30]!r} is not usable (taken, reserved, or not a-z0-9_-)")
                    name = wanted
                    st = self._one(idx, name, data)
                except Exception as e:          # a bad file is skipped whole; the others are still read
                    idx.conn().rollback()
                    if name:
                        clear_facts(idx, name)  # whatever it had stored before it failed
                        idx.conn().commit()
                    skipped.append(f"{base}: {type(e).__name__}: {str(e)[:120]}")
                    continue
                read.append(name)
                idx.set_meta("facts_layers", ",".join(read))
                idx.conn().commit()
                for k in total:
                    total[k] += st.get(k, 0)
                if data.get("commit"):
                    commits.add(str(data["commit"]))
            out = dict(total, sources=read)
            if skipped:
                out["skipped"] = skipped[:10]
            if len(commits) == 1:
                out["commit"] = commits.pop()
            if not read:
                out["nothing"] = True
            idx.conn().commit()
            return out

    def _one(self, idx: Index, name: str, data: dict) -> dict:
        facts = Facts(idx, name)

        def rows(key):
            v = data.get(key) or []
            return [r for r in v if isinstance(r, dict)] if isinstance(v, list) else []

        def file_of(rel):
            rel = str(rel or "")
            return facts.file(rel, _LANG.get(os.path.splitext(rel)[1].lower(), "other"))

        for s in rows("symbols"):
            fid = file_of(s.get("path"))
            sym = str(s.get("name") or "")
            parent = str(s.get("parent") or "")
            if fid is None or not sym:
                facts.unresolved += 1
                continue
            if facts.has_symbol(fid, f"{parent}.{sym}" if parent else sym):
                facts.known += 1
                continue
            facts.symbol(fid, sym, str(s.get("kind") or "function"), _int(s.get("line"), 1), _int(s.get("end"), 0),
                         parent, str(s.get("signature") or ""), str(s.get("doc") or ""))
        for u in rows("usages"):
            path = str(u.get("path") or "")
            fid = facts.files.get(path) if path in facts.files else file_of(path)
            to_fid = facts.files.get(str(u.get("target_path") or ""))
            kind = str(u.get("kind") or "ref")
            facts.usage(fid, _int(u.get("line"), 0), str(u.get("in") or ""), to_fid, str(u.get("target") or ""),
                        kind if kind in _KINDS else "ref")
        for n in rows("notes"):
            text = " ".join(str(n.get("text") or "").split())[:400]
            kind = str(n.get("kind") or "area")
            if text and kind in ("area", "flow"):
                facts.note(str(n.get("about") or "").strip("/"), kind, text)
        return facts.done()


def _int(v, default: int) -> int:
    try:
        n = int(v)
    except (TypeError, ValueError, OverflowError):
        return default
    return n if 0 <= n < 2 ** 31 else default


register(FactsFiles())
