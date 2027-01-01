"""The part of the code graph an answer is built from, as nodes and edges.

`graph_walk` takes the evidence that was gathered for a question and returns
the symbols it is about, the files they are in, who uses them and what they
use - in the order they were reached. The chat UI draws this while the model
writes the answer, so what moves on screen is the real neighbourhood of the
question in the index, not decoration.

Everything here is read from the index; nothing is guessed. A question with
no subject in the code (small talk, a name that does not exist) gives an
empty walk.
"""
from __future__ import annotations

import os

MOST_SUBJECTS = 4
PER_SUBJECT = 5          # callers, and callees, drawn per subject


def graph_walk(engine, ev, repo: str | None = None, most: int = 40) -> dict:
    """{"nodes": [{id, label, role, kind, path, line, step}], "edges": [{from, to, kind}], "summary": str}

    Roles: "subject" (what the question is about), "file" (where it is),
    "caller" (uses the subject), "callee" (the subject uses it),
    "considered" (a name that was weighed and not chosen).
    `step` is the order of the visit, starting at 1.
    """
    nodes: dict = {}
    edges: list = []
    seen_edges = set()

    def node(nid, label, role, kind="", path="", line=0):
        if nid in nodes:
            return nid
        if len(nodes) >= most:
            return None
        nodes[nid] = {"id": nid, "label": label, "role": role, "kind": kind, "path": path, "line": line,
                      "step": len(nodes) + 1}
        return nid

    def edge(a, b, kind):
        if a and b and a != b and (a, b) not in seen_edges:
            seen_edges.add((a, b))
            edges.append({"from": a, "to": b, "kind": kind})

    def file_node(idx, path):
        return node("f:" + path, os.path.basename(path), "file", "file", engine.path(idx, path))

    if getattr(ev, "intent", "") in ("none", "other"):
        return {"nodes": [], "edges": [], "summary": ""}

    counts = {"caller": 0, "callee": 0}
    subjects = []
    for name in list(getattr(ev, "focus", []) or [])[:MOST_SUBJECTS]:
        hit, _alts = engine._resolve_symbol(name, repo)
        if hit is None:
            continue
        idx, r = hit.idx, hit.row
        sid = f"s:{r['path']}:{r['qname']}"
        if sid in nodes:
            continue
        if not node(sid, _short(r["qname"]), "subject", r["kind"], engine.path(idx, r["path"]), r["line"]):
            break
        subjects.append((sid, idx, r))
        edge(sid, file_node(idx, r["path"]), "in")

    # the subjects first, then each one's neighbourhood: the order a reader would follow
    for sid, idx, r in subjects:
        c = idx.conn()
        callers = c.execute(
            "SELECT r.from_name AS owner, f.path AS path, MIN(r.line) AS line, COUNT(*) AS n"
            " FROM refs r JOIN files f ON f.id = r.file_id"
            " WHERE r.to_file = ? AND r.to_name = ? AND r.kind != 'import'"
            " AND NOT (r.file_id = ? AND r.from_name = ?)"
            " GROUP BY r.file_id, r.from_name ORDER BY f.role, n DESC, f.path LIMIT ?",
            (r["file_id"], r["qname"], r["file_id"], r["qname"], PER_SUBJECT)).fetchall()
        for row in callers:
            owner = _short(row["owner"] or "")
            cid = node(f"s:{row['path']}:{row['owner'] or ''}", owner or os.path.basename(row["path"]), "caller",
                       "function" if owner else "file", engine.path(idx, row["path"]), row["line"])
            if cid and nodes[cid]["role"] == "caller":
                counts["caller"] += 1
            edge(cid, sid, "uses")
        for row in engine._callee_rows(idx, r["file_id"], r["qname"], r["kind"])[:PER_SUBJECT]:
            cid = node(f"s:{row['path']}:{row['to_name']}", _short(row["to_name"]), "callee", row["skind"],
                       engine.path(idx, row["path"]), row["sline"])
            if cid and nodes[cid]["role"] == "callee":
                counts["callee"] += 1
            edge(sid, cid, "calls")

    if not subjects:
        # nothing was named: the files the evidence quotes are what was reached
        for src in list(getattr(ev, "sources", []) or [])[:8]:
            path = src.split(":")[0]
            if path:
                node("f:" + path, os.path.basename(path), "file", "file", path)

    names = {n["label"] for n in nodes.values()}
    for cand in list(getattr(ev, "candidates", []) or [])[:4]:
        if _short(cand) not in names and " " not in cand:       # a symbol name, not a document's title
            node("c:" + cand, _short(cand), "considered")

    return {"nodes": list(nodes.values()), "edges": edges, "summary": _summary(nodes, subjects, counts)}


def _short(qname: str) -> str:
    """`History.redo` stays; `a.b.c.d` becomes `c.d`."""
    return ".".join(qname.split(".")[-2:])


def _summary(nodes: dict, subjects: list, counts: dict) -> str:
    if not nodes:
        return ""
    if not subjects:
        n = sum(1 for v in nodes.values() if v["role"] == "file")
        return f"Reading {n} file{'s' if n != 1 else ''}" if n else ""
    labels = [_short(r["qname"]) for _sid, _idx, r in subjects]
    head = ", ".join(labels[:2]) + (f" and {len(labels) - 2} more" if len(labels) > 2 else "")
    parts = []
    if counts["caller"]:
        parts.append(f"used in {counts['caller']} place{'s' if counts['caller'] != 1 else ''}")
    if counts["callee"]:
        parts.append(f"uses {counts['callee']} other symbol{'s' if counts['callee'] != 1 else ''}")
    return f"Found {head}" + (": " + ", ".join(parts) if parts else "")
