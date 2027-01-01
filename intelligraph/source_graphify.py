"""graphify (`graphify-out/graph.json`) as a source.

What is taken from it:
  * named areas of the codebase, for the repository overview. graphify names its areas with a model;
    run without one it writes "Community 7", and such areas are skipped.
  * usages: an edge from a file to a symbol defined in another file, when the index knows both the
    file and the symbol and has no usage of that symbol in that file yet. graphify's line numbers
    point at import lines, so only whole files are added, never extra lines.
"""
from __future__ import annotations

import json
import os
from collections import Counter, defaultdict

from .index import Index
from .sources import Facts, Source, clear_facts, find_input, plural, register
from .textutil import norm_path

NAME = "graphify"
USE = {"calls": "call", "imports": "ref", "references": "ref", "inherits": "extends", "implements": "extends",
       "extends": "extends"}
_FAMILY = {"ts": "js", "tsx": "js", "js": "js", "jsx": "js", "mjs": "js", "cjs": "js", "mts": "js", "cts": "js"}


def _family(path: str) -> str:
    ext = os.path.splitext(path)[1].lstrip(".").lower()
    return _FAMILY.get(ext, ext)


def _line(loc) -> int:
    try:
        return int(str(loc or "").lstrip("L").split("-")[0] or 0)
    except ValueError:
        return 0


class Graphify(Source):
    name = NAME
    title = "graphify"
    provides = ("areas", "usages")
    order = 30

    def locate(self, idx: Index) -> str:
        return find_input(idx, "graphify-out/graph.json", "graph.json")

    def summary(self, stats: dict) -> str:
        parts = []
        if stats.get("areas"):
            parts.append(plural(stats["areas"], "named area"))
        if stats.get("usages"):
            parts.append(f"{plural(stats['usages'], 'usage')} in files where the reader had none")
        if not parts:
            return ("nothing new" + (" (its areas have no names: naming them is graphify's model step)"
                                     if stats.get("unnamed_areas") else ""))
        return ", ".join(parts)

    def ingest(self, idx: Index, where: str) -> dict:
        return ingest_graphify(idx, where)


register(Graphify())


def ingest_graphify(idx: Index, graph_json: str) -> dict:
    with open(graph_json, encoding="utf-8") as f:
        g = json.load(f)
    if not isinstance(g, dict):
        raise ValueError("not a graphify graph (no object at the top)")
    nodes = [n for n in (g.get("nodes") or []) if isinstance(n, dict)]
    labels = {}
    lab_path = os.path.join(os.path.dirname(graph_json), ".graphify_labels.json")
    try:
        with open(lab_path, encoding="utf-8") as f:
            labels = json.load(f) or {}
    except (OSError, ValueError):
        labels = {}
    if not isinstance(labels, dict):
        labels = {}
    groups: dict = defaultdict(list)
    for n in nodes:
        if n.get("community") is None or n.get("file_type") != "code":
            continue
        groups[str(n["community"])].append(n)
    areas = unnamed = 0
    with idx._write_lock:
        clear_facts(idx, NAME)
        facts = Facts(idx, NAME)
        for cid, members in groups.items():
            label = str(labels.get(cid) or "").strip()
            if len(members) < 3:
                continue
            if not label or label.lower() == f"community {cid}".lower():
                unnamed += 1          # an unnamed area adds nothing over the directory layout
                continue
            dirs = Counter(os.path.dirname(norm_path(m.get("source_file") or "")) for m in members)
            where = dirs.most_common(1)[0][0] if dirs else ""
            names = [m.get("label", "") for m in members
                     if m.get("label") and "." not in m["label"] and " " not in m["label"]][:6]
            facts.note(where, "area",
                       f"{label} ({len(members)} nodes, mostly {where or '.'})" + (": " + ", ".join(names) if names else ""))
            areas += 1
        # usages the index does not have yet
        by_id = {n["id"]: n for n in nodes if isinstance(n.get("id"), (str, int))}
        c = idx.conn()
        sym_cache: dict = {}

        def symbol_at(fid: int, name: str, line: int):
            key = (fid, name)
            if key not in sym_cache:
                sym_cache[key] = c.execute("SELECT qname, line FROM symbols WHERE file_id=? AND name=?", key).fetchall()
            rows = sym_cache[key]
            if len(rows) == 1:
                return rows[0][0]
            near = [r[0] for r in rows if line and abs(r[1] - line) <= 2]
            return near[0] if len(near) == 1 else None

        for e in g.get("links") or g.get("edges") or []:
            if not isinstance(e, dict) or not isinstance(e.get("relation"), str):
                continue
            if not isinstance(e.get("source"), (str, int)) or not isinstance(e.get("target"), (str, int)):
                continue
            kind = USE.get(e["relation"])
            if not kind or str(e.get("confidence") or "EXTRACTED").upper() != "EXTRACTED":
                continue
            s, t = by_id.get(e.get("source")), by_id.get(e.get("target"))
            if not s or not t:
                continue
            from_path = norm_path(e.get("source_file") or s.get("source_file") or "")
            to_path = norm_path(t.get("source_file") or "")
            if not from_path or not to_path or from_path == to_path or _family(from_path) != _family(to_path):
                continue
            fid, to_fid = facts.files.get(from_path), facts.files.get(to_path)
            if fid is None or to_fid is None:
                facts.unresolved += 1
                continue
            name = str(t.get("label") or "").strip().rstrip("()").lstrip(".")
            qname = symbol_at(to_fid, name, _line(t.get("source_location"))) if name else None
            if not qname:
                facts.unresolved += 1
                continue
            owner = str(s.get("label") or "").strip().rstrip("()").lstrip(".")
            if "." in owner or " " in owner or "/" in owner:      # a file node, not a symbol
                owner = ""
            facts.usage(fid, _line(e.get("source_location")), owner, to_fid, qname, kind, only_new_files=True)
        out = facts.done(nodes=len(nodes), areas=areas, unnamed_areas=unnamed)
    if g.get("built_at_commit"):
        out["commit"] = str(g["built_at_commit"])[:12]
    return out
