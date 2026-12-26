"""Optional graph layers merged into an index.

* code-review-graph (`.code-review-graph/graph.db`): symbols, calls and
  inheritance for languages the built-in scanners do not parse (Go, Java, C#,
  Rust, ...), plus execution flows for the repository overview.
* graphify (`graphify-out/graph.json`): named communities ("areas").

Both are read-only inputs. A layer is re-ingested only when its file changes.
Layers can also be dropped next to the index (see `layer_dir`) — that is where
`intelligraph sync` puts graphs downloaded from a pod.
"""

from __future__ import annotations

import json
import os
import sqlite3
from collections import Counter, defaultdict

from .index import LAYER_FILE_MTIME, Index, file_role, lang_of
from .textutil import norm_path, terms_of

CRG_KIND = {"Class": "class", "Function": "function", "Test": "function", "Type": "type",
            "Interface": "interface", "Enum": "enum", "Struct": "class", "Trait": "interface"}
CRG_EDGE = {"CALLS": "call", "INHERITS": "extends", "IMPLEMENTS": "extends", "REFERENCES": "ref"}
CODE_EXTS = frozenset("""
.go .java .kt .kts .cs .rs .rb .php .swift .c .h .cc .cpp .cxx .hpp .hh .m .mm .scala .lua .dart
.ex .exs .erl .hs .clj .groovy .pl .r .jl .sh .bash .ps1 .vue .svelte .sql .zig .nim .ml .fs .vb
""".split())


def layer_dir(idx: Index) -> str:
    return os.path.splitext(idx.db_path)[0] + ".layers"


def _find(idx: Index, *candidates: str) -> str:
    for base in (idx.root, layer_dir(idx)):
        for rel in candidates:
            p = os.path.join(base, rel)
            if os.path.isfile(p):
                return p
    return ""


def _sig(path: str) -> str:
    try:
        s = os.stat(path)
        return f"{path}:{s.st_mtime_ns}:{s.st_size}"
    except OSError:
        return ""


def ingest_all(idx: Index) -> str:
    """Ingest whichever layers exist; returns e.g. "scan+crg+graphify"."""
    if not os.path.isdir(idx.root):
        # snapshot index (no checkout): its layers were ingested where it was built
        return idx.meta("layers") or "scan"
    names = ["scan"]
    crg = _find(idx, ".code-review-graph/graph.db", "graph.db")
    if crg:
        sig = _sig(crg)
        if idx.meta("crg_sig") != sig:
            try:
                stats = ingest_crg(idx, crg)
                idx.set_meta("crg_sig", sig)
                idx.set_meta("crg_stats", json.dumps(stats))
                idx.conn().commit()
            except sqlite3.DatabaseError as e:
                idx.set_meta("crg_stats", json.dumps({"error": str(e)}))
                idx.conn().commit()
        names.append("crg")
    elif idx.meta("crg_sig"):
        _clear_layer(idx, "crg")
        idx.set_meta("crg_sig", "")
        idx.conn().commit()
    gfy = _find(idx, "graphify-out/graph.json", "graph.json")
    if gfy:
        sig = _sig(gfy)
        if idx.meta("graphify_sig") != sig:
            try:
                stats = ingest_graphify(idx, gfy)
                idx.set_meta("graphify_sig", sig)
                idx.set_meta("graphify_stats", json.dumps(stats))
                idx.conn().commit()
            except (ValueError, OSError) as e:
                idx.set_meta("graphify_stats", json.dumps({"error": str(e)}))
                idx.conn().commit()
        names.append("graphify")
    layers = "+".join(names)
    if idx.meta("layers") != layers:
        idx.set_meta("layers", layers)
        idx.conn().commit()
    return layers


def _clear_layer(idx: Index, layer: str):
    c = idx.conn()
    c.execute("DELETE FROM terms WHERE sym_id IN (SELECT id FROM symbols WHERE layer=?)", (layer,))
    c.execute("DELETE FROM symbols WHERE layer=?", (layer,))
    c.execute("DELETE FROM refs WHERE layer=?", (layer,))
    c.execute("DELETE FROM notes WHERE layer=?", (layer,))
    if layer == "crg":
        c.execute("DELETE FROM imports WHERE file_id IN (SELECT id FROM files WHERE mtime=?)", (LAYER_FILE_MTIME,))
        c.execute("DELETE FROM fterms WHERE file_id IN (SELECT id FROM files WHERE mtime=?)", (LAYER_FILE_MTIME,))
        c.execute("DELETE FROM files WHERE mtime=?", (LAYER_FILE_MTIME,))


def _relativizer(idx: Index, paths: list[str], declared_root: str):
    """Map the layer's file paths (absolute, possibly recorded on another
    machine or OS) to repo-relative paths."""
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
    rel = _relativizer(idx, file_paths, declared)

    def col(name, default="NULL"):
        return name if name in ncols else f"{default} AS {name}"

    with idx._write_lock:
        c = idx.conn()
        _clear_layer(idx, "crg")
        files = {r["path"]: r["id"] for r in c.execute("SELECT id, path FROM files")}
        scanned = set(files)
        # 1. files of languages the scanners do not cover
        new_files = 0
        for fp in file_paths:
            r = rel(fp)
            if not r or r in files or lang_of(r):
                continue
            ext = os.path.splitext(r)[1].lower()
            if ext not in CODE_EXTS:
                continue
            nlines, size = 0, 0
            try:
                full = idx.abspath(r)
                size = os.path.getsize(full)
                with open(full, "rb") as f:
                    nlines = f.read().count(b"\n") + 1
            except OSError:
                pass
            cur = c.execute("INSERT INTO files(path, lang, mtime, size, nlines, role) VALUES(?,?,?,?,?,?)",
                            (r, ext.lstrip("."), LAYER_FILE_MTIME, size, nlines, file_role(r)))
            files[r] = cur.lastrowid
            new_files += 1
            c.executemany("INSERT INTO fterms VALUES(?, ?)",
                          [(t, cur.lastrowid) for t in set(terms_of(os.path.splitext(r)[0]))])
        layer_files = {p: i for p, i in files.items() if p not in scanned}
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
        # 3. edges that start in a layer file
        nrefs = 0
        ref_rows, imp_rows = [], []
        if {"kind", "source_qualified", "target_qualified", "file_path"} <= ecols:
            ex = "extra" if "extra" in ecols else "'{}' AS extra"
            ln = "line" if "line" in ecols else "0 AS line"
            for e in src.execute(f"SELECT kind, source_qualified, target_qualified, file_path, {ln}, {ex} FROM edges"):
                r = rel(e["file_path"])
                fid = layer_files.get(r)
                if fid is None:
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
        idx._recount(c)
        c.commit()
    return {"files": new_files, "symbols": nsyms, "refs": nrefs, "flows": nflows}


def ingest_graphify(idx: Index, graph_json: str) -> dict:
    with open(graph_json, encoding="utf-8") as f:
        g = json.load(f)
    nodes = g.get("nodes") or []
    labels = {}
    lab_path = os.path.join(os.path.dirname(graph_json), ".graphify_labels.json")
    try:
        with open(lab_path, encoding="utf-8") as f:
            labels = json.load(f) or {}
    except (OSError, ValueError):
        labels = {}
    groups: dict = defaultdict(list)
    for n in nodes:
        if n.get("community") is None or n.get("file_type") != "code":
            continue
        groups[str(n["community"])].append(n)
    areas = 0
    with idx._write_lock:
        c = idx.conn()
        c.execute("DELETE FROM notes WHERE layer='graphify'")
        for cid, members in groups.items():
            label = str(labels.get(cid) or "").strip()
            if not label or label.lower() == f"community {cid}".lower() or len(members) < 3:
                continue      # unnamed communities add nothing over the directory layout
            dirs = Counter(os.path.dirname(norm_path(m.get("source_file") or "")) for m in members)
            where = dirs.most_common(1)[0][0] if dirs else ""
            names = [m.get("label", "") for m in members
                     if m.get("label") and "." not in m["label"] and " " not in m["label"]][:6]
            text = f"{label} ({len(members)} nodes, mostly {where or '.'})" + (": " + ", ".join(names) if names else "")
            c.execute("INSERT INTO notes VALUES(?, 'area', ?, 'graphify')", (where, text))
            areas += 1
        c.commit()
    return {"nodes": len(nodes), "areas": areas}
