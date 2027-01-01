"""code-review-graph (`.code-review-graph/graph.db`) as a source.

What is taken from it:
  * symbols, calls and inheritance in files the built-in reader cannot parse (Go, Java, C#, Rust, ...)
  * its execution flows, for the repository overview
  * for files the reader does parse: calls and references it resolved to a definition and the reader
    did not record. Only edges it read off the code are used, a method call only when it knew the type
    of the receiver, and each one only if the line it points at names the target.
"""
from __future__ import annotations

import json
import os
import sqlite3
from collections import defaultdict

from .index import LAYER_FILE_MTIME, Index, lang_of
from .sources import Facts, Source, clear_facts, find_input, plural, register, relativizer
from .textutil import norm_path, terms_of

NAME = "crg"
CRG_KIND = {"Class": "class", "Function": "function", "Test": "function", "Type": "type",
            "Interface": "interface", "Enum": "enum", "Struct": "class", "Trait": "interface"}
CRG_EDGE = {"CALLS": "call", "INHERITS": "extends", "IMPLEMENTS": "extends", "REFERENCES": "ref"}
CODE_EXTS = frozenset("""
.go .java .kt .kts .cs .rs .rb .php .swift .c .h .cc .cpp .cxx .hpp .hh .m .mm .scala .lua .dart
.ex .exs .erl .hs .clj .groovy .pl .r .jl .sh .bash .ps1 .vue .svelte .sql .zig .nim .ml .fs .vb
""".split())


class CodeReviewGraph(Source):
    name = NAME
    title = "code-review-graph"
    provides = ("symbols", "calls", "usages", "flows")
    languages = ("go", "java", "kotlin", "c#", "rust", "ruby", "php", "swift", "c", "c++", "and more")
    order = 20
    version = 2

    def locate(self, idx: Index) -> str:
        return find_input(idx, ".code-review-graph/graph.db", "graph.db")

    def summary(self, stats: dict) -> str:
        parts = []
        if stats.get("files"):
            parts.append(f"{plural(stats['files'], 'file')} in other languages"
                         f" ({plural(stats.get('symbols', 0), 'symbol')}, {plural(stats.get('refs', 0), 'call')})")
        if stats.get("usages"):
            parts.append(f"{plural(stats['usages'], 'usage')} in TypeScript/JavaScript the reader had only by name"
                         " or not at all")
        if stats.get("flows"):
            parts.append(plural(stats["flows"], "flow"))
        return ", ".join(parts) if parts else "nothing new"

    def ingest(self, idx: Index, where: str) -> dict:
        return ingest_crg(idx, where)


register(CodeReviewGraph())


def ingest_crg(idx: Index, db_path: str) -> dict:
    src = sqlite3.connect(f"file:{norm_path(os.path.abspath(db_path))}?mode=ro", uri=True, timeout=10)
    src.row_factory = sqlite3.Row
    try:
        return _ingest_crg(idx, src)
    finally:
        src.close()


def _ingest_crg(idx: Index, src) -> dict:
    ncols = {r[1] for r in src.execute("PRAGMA table_info(nodes)")}
    if not {"kind", "name", "file_path"} <= ncols:
        raise sqlite3.DatabaseError("not a code-review-graph database (no nodes table)")
    ecols = {r[1] for r in src.execute("PRAGMA table_info(edges)")}
    declared = ""
    try:
        row = src.execute("SELECT value FROM metadata WHERE key='repo_root'").fetchone()
        declared = row[0] if row else ""
    except sqlite3.DatabaseError:
        pass
    file_paths = [r[0] for r in src.execute("SELECT DISTINCT file_path FROM nodes")]
    rel = relativizer(idx, file_paths, declared)

    def col(name, default="NULL"):
        return name if name in ncols else f"{default} AS {name}"

    with idx._write_lock:
        c = idx.conn()
        clear_facts(idx, NAME)
        facts = Facts(idx, NAME)
        files = facts.files
        # files the reader reads; a file another source added is neither read by the reader nor ours
        scanned = {r["path"] for r in c.execute("SELECT path FROM files WHERE mtime != ?", (LAYER_FILE_MTIME,))}
        # 1. files of languages the scanners do not cover
        layer_files = {}
        for fp in file_paths:
            r = rel(fp)
            if not r or r in scanned or r in layer_files or lang_of(r):
                continue
            ext = os.path.splitext(r)[1].lower()
            if ext not in CODE_EXTS:
                continue
            fid = facts.file(r, ext.lstrip("."))
            if fid is not None:
                layer_files[r] = fid
        new_files = len(layer_files)
        # 2. symbols
        by_qualified: dict[str, tuple] = {}
        by_name: dict[str, list] = defaultdict(list)
        node_name: dict[int, str] = {}
        nsyms = 0
        term_rows = []
        q = (f"SELECT id, kind, name, qualified_name, file_path, line_start, line_end, {col('parent_name')},"
             f" {col('signature')}, {col('docstring')}, {col('params')}, {col('return_type')}, {col('is_test', '0')}"
             " FROM nodes")
        for n in src.execute(q):
            node_name[n["id"]] = n["name"]
            r = rel(n["file_path"])
            fid = files.get(r)
            if fid is None:
                continue
            kind = CRG_KIND.get(n["kind"])
            if r in scanned:
                if kind:
                    sym = (n["qualified_name"] or "").split("::", 1)
                    by_qualified[n["qualified_name"]] = (fid, sym[1] if len(sym) == 2 else n["name"])
                continue
            if not kind:
                continue
            parent = n["parent_name"] or ""
            name = n["name"]
            if kind == "function" and parent:
                kind = "method"
            qname = f"{parent}.{name}" if parent else name
            sig = (n["signature"] or "").strip()
            if not sig or sig.startswith("def "):
                sig = f"{name}{n['params'] or ''}" + (f" -> {n['return_type']}" if n["return_type"] else "")
            line = n["line_start"] or 1
            end = max(n["line_end"] or line, line)
            cur = c.execute(
                "INSERT INTO symbols(file_id, name, lname, qname, kind, line, end, parent, sig, doc, exported, layer)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,'crg')",
                (fid, name, name.lower(), qname, kind, line, end, parent, sig[:200],
                 (n["docstring"] or "").strip().split("\n")[0][:200], 0 if name.startswith("_") else 1))
            sid = cur.lastrowid
            nsyms += 1
            by_qualified[n["qualified_name"]] = (fid, qname)
            by_name[name].append((fid, qname))
            seen = {t: 3 for t in terms_of(name)}
            for t in terms_of(parent):
                seen.setdefault(t, 1)
            for t in terms_of(os.path.splitext(r)[0]):
                seen.setdefault(t, 1)
            term_rows.extend((t, sid, w) for t, w in seen.items())
        c.executemany("INSERT INTO terms VALUES(?,?,?)", term_rows)
        # 3. edges that start in a layer file; edges in files the reader parses are kept for step 5
        nrefs = 0
        ref_rows, imp_rows = [], []
        in_read_files = []
        if {"kind", "source_qualified", "target_qualified", "file_path"} <= ecols:
            ex = "extra" if "extra" in ecols else "'{}' AS extra"
            ln = "line" if "line" in ecols else "0 AS line"
            res = "target_resolution" if "target_resolution" in ecols else "'direct' AS target_resolution"
            tier = "confidence_tier" if "confidence_tier" in ecols else "'EXTRACTED' AS confidence_tier"
            for e in src.execute(
                    f"SELECT kind, source_qualified, target_qualified, file_path, {ln}, {ex}, {res}, {tier} FROM edges"):
                r = rel(e["file_path"])
                fid = layer_files.get(r)
                if fid is None:
                    # only what it read off the code; an INFERRED edge is a guess by name (`x.run()` -> some `run`)
                    if (r in scanned and e["kind"] in CRG_EDGE and e["target_resolution"] == "direct"
                            and e["confidence_tier"] == "EXTRACTED"):
                        sq = e["source_qualified"] or ""
                        in_read_files.append((files[r], e["line"] or 0, sq.split("::", 1)[1] if "::" in sq else "",
                                              e["target_qualified"], CRG_EDGE[e["kind"]],
                                              '"receiver_resolution"' in (e["extra"] or "")))
                    continue
                if e["kind"] == "IMPORTS_FROM":
                    tgt = files.get(rel(e["target_qualified"].split("::")[0]))
                    imp_rows.append((fid, e["line"] or 0, rel(e["target_qualified"]) or e["target_qualified"],
                                     tgt, "[]", 0, 0, e["line"] or 0))
                    continue
                kind = CRG_EDGE.get(e["kind"])
                if not kind:
                    continue
                sq = e["source_qualified"] or ""
                from_name = sq.split("::", 1)[1] if "::" in sq else ""
                target = by_qualified.get(e["target_qualified"])
                if target is None:
                    claimed = ""
                    try:
                        claimed = (json.loads(e["extra"] or "{}") or {}).get("claimed_endpoint", "")
                    except ValueError:
                        pass
                    target = by_qualified.get(claimed) if claimed else None
                if target is None:
                    bare = e["target_qualified"].split("::")[-1].split(".")[-1]
                    cands = by_name.get(bare) or []
                    same = [t for t in cands if t[0] == fid]
                    if len(same) == 1:
                        target = same[0]
                    elif len(cands) == 1:
                        target = cands[0]
                if target is None:
                    continue
                ref_rows.append((fid, e["line"] or 0, from_name, target[0], target[1], "", kind, 0, "crg"))
                nrefs += 1
        c.executemany("INSERT INTO refs(file_id, line, from_name, to_file, to_name, member, kind, flags, layer)"
                      " VALUES(?,?,?,?,?,?,?,?,?)", ref_rows)
        c.executemany("INSERT INTO imports VALUES(?,?,?,?,?,?,?,?)", imp_rows)
        # 4. execution flows -> notes for the overview
        nflows = 0
        try:
            for f in src.execute("SELECT name, path_json, criticality, file_count FROM flows"
                                 " ORDER BY criticality DESC LIMIT 12"):
                try:
                    ids = json.loads(f["path_json"])
                except ValueError:
                    continue
                names = []
                for i in ids:
                    nm = node_name.get(i)
                    if nm and nm not in names:
                        names.append(nm)
                if len(names) >= 3:
                    c.execute("INSERT INTO notes VALUES('', 'flow', ?, 'crg')",
                              (" → ".join(names[:7]) + (" …" if len(names) > 7 else ""),))
                    nflows += 1
        except sqlite3.DatabaseError:
            pass
        # 5. what it resolved in files the reader parses and the reader did not record
        untyped = 0
        for fid, line, owner, target_q, kind, typed in in_read_files:
            target = by_qualified.get(target_q)
            if target is None or (target[0] == fid and (not owner or owner == target[1])):
                continue                    # unknown target, or a symbol "using" itself on its own lines
            if "." in target[1] and not typed:
                # a call of a method counts only when the graph knew the type of what it is called on:
                # that is the one thing it has and the reader has not. Without it, it matched by name too.
                untyped += 1
                continue
            facts.usage(fid, line, owner, target[0], target[1], kind, check_text=True)
        idx._recount(c)
        c.commit()
    commit = ""
    try:
        row = src.execute("SELECT value FROM metadata WHERE key='git_head_sha'").fetchone()
        commit = (row[0] or "")[:12] if row else ""
    except sqlite3.DatabaseError:
        pass
    out = {"files": new_files, "symbols": nsyms, "refs": nrefs, "flows": nflows,
           "usages": facts.added["usages"], "already_known": facts.known}
    if facts.rejected or untyped:
        out["rejected"] = facts.rejected + untyped
    if commit:
        out["commit"] = commit
    return out
