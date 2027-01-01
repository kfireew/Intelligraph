"""Areas: the parts of a repository, worked out from the index alone.

A question that names no code ("where is the feature that lets a trusted person get into my
account?") cannot be answered by looking names up: no word of it is in the code. What helps is a
short list of the repository's parts that a model can read and choose from. This module builds
that list. No model is involved in building it.

How: folders small enough to be one thing are the units. Two units belong together when their
files reference each other, not counting the files that everything references (a logger, a
translation helper), and a little when they sit next to each other. Units are then grouped so
that references stay inside groups as much as possible (the Louvain method, written out here
because nothing outside the standard library may be needed). A group is named by rule: the words
most of its files have in their folder path.

Measured in bench/README.md ("Does a map of the repository give better answers?").
"""
from __future__ import annotations

import json
import math
import os
import re
from collections import Counter, defaultdict

from .index import ROLE_TEST, Index

KIND = "areamap"            # notes.kind of one stored area (text = JSON)
UNIT_MAX = 60               # a folder with more code files than this is looked into (fewer in a small repository)
UNIT_MIN = 5                # folders and areas smaller than this are not worth a line
MAX_AREAS = 60              # the list has to fit a small context window
MIN_AREAS = 4               # fewer than this and the folder layout says it all
RESOLUTIONS = (8.0, 6.0, 4.0, 3.0, 2.0, 1.5, 1.0)      # finest grouping first; the first that fits is taken
_PATH_WORDS = re.compile(r"[/\-_.* ]+")
_DULL = frozenset("src app apps lib libs common ts js".split())
_KINDS = ("class", "function", "interface", "type", "enum", "const")


# ── grouping ───────────────────────────────────────────────────────
def louvain(nodes: list, edges: dict, resolution: float = 1.0) -> list:
    """Groups of `nodes` (any hashable, sortable values) for an undirected weighted graph given as
    {(a, b): weight}. Deterministic: nodes are visited in sorted order."""
    nodes = sorted(nodes)
    adj: dict = {n: {} for n in nodes}
    for (a, b), w in edges.items():
        if a == b or w <= 0 or a not in adj or b not in adj:
            continue
        adj[a][b] = adj[a].get(b, 0.0) + w
        adj[b][a] = adj[b].get(a, 0.0) + w
    members = {n: [n] for n in nodes}                 # node of the current level -> original nodes
    while True:
        m2 = sum(sum(v.values()) for v in adj.values())
        if m2 <= 0:
            break
        order = sorted(adj)
        comm = {n: n for n in order}
        degree = {n: sum(adj[n].values()) for n in order}
        total = dict(degree)                          # community -> sum of its nodes' degrees
        moved_any = False
        for _ in range(50):
            moved = False
            for n in order:
                here = comm[n]
                links: dict = defaultdict(float)
                for other, w in adj[n].items():
                    if other != n:
                        links[comm[other]] += w
                total[here] -= degree[n]
                best, best_gain = here, links.get(here, 0.0) - resolution * total[here] * degree[n] / m2
                for c in sorted(links):
                    gain = links[c] - resolution * total[c] * degree[n] / m2
                    if gain > best_gain + 1e-12:
                        best, best_gain = c, gain
                total[best] += degree[n]
                if best != here:
                    comm[n] = best
                    moved = moved_any = True
            if not moved:
                break
        if not moved_any:
            break
        # next level: every community becomes one node
        new_members: dict = defaultdict(list)
        for n in order:
            new_members[comm[n]].extend(members[n])
        new_adj: dict = {c: {} for c in new_members}
        for a in order:
            ca = comm[a]
            for b, w in adj[a].items():
                cb = comm[b]
                new_adj[ca][cb] = new_adj[ca].get(cb, 0.0) + w
        members, adj = dict(new_members), new_adj
    return [sorted(v) for v in members.values()]


def _units(paths: dict) -> dict:
    """file id -> unit, where a unit is a folder ("a/b") or what lies directly in a large one ("a/b/*").
    In a smaller repository a folder counts as large sooner, so that there is something to group."""
    unit_max = max(12, min(UNIT_MAX, len(paths) // 40))
    below: dict = defaultdict(int)
    kids: dict = defaultdict(set)
    for p in paths.values():
        parts = p.split("/")[:-1]
        for d in range(len(parts) + 1):
            key = "/".join(parts[:d])
            below[key] += 1
            if d < len(parts):
                kids[key].add("/".join(parts[:d + 1]))
    name_of: dict = {}

    def walk(d):
        big = sorted(k for k in kids[d] if below[k] >= UNIT_MIN)
        if below[d] <= unit_max or not big:
            name_of[d] = d
            return
        for k in big:
            walk(k)
        if below[d] - sum(below[k] for k in big) >= UNIT_MIN:
            name_of[d] = d + "/*"

    walk("")
    out = {}
    for fid, p in paths.items():
        d = os.path.dirname(p)
        while True:
            if d in name_of:
                out[fid] = name_of[d]
                break
            if not d:
                break
            d = os.path.dirname(d)
    return out


def _folder(unit: str) -> str:
    return unit[:-2] if unit.endswith("/*") else unit


def _words(folder: str) -> list:
    return [w for w in _PATH_WORDS.split(folder) if w and w not in _DULL]


def rule_name(folders: list) -> str:
    """A name without a model: the three words most of the area's files have in their folder path, most
    common first. Nothing cleverer: leaving out the words many areas share (`feature` under
    `feature-libs/`) reads better, and Qwen 3.5 9B then picked the right area for 26 of 34 questions
    instead of 29."""
    cnt: Counter = Counter()
    for folder, n in folders:
        for w in set(_words(folder)):
            cnt[w] += n
    return " / ".join(w for w, _n in sorted(cnt.items(), key=lambda kv: (-kv[1], kv[0]))[:3])


def build(idx: Index) -> list:
    """The areas of one index, largest first: [{"name", "files", "folders": [[folder, files]], "keys": [names]}]."""
    c = idx.conn()
    paths = {r[0]: r[1] for r in c.execute(
        "SELECT id, path FROM files WHERE role != ? AND lang NOT IN ('md', '') AND path NOT LIKE '%.d.ts'"
        " AND path NOT LIKE '%.config.%'", (ROLE_TEST,))}
    if len(paths) < UNIT_MIN * MIN_AREAS:
        return []
    unit_of = _units(paths)
    members: dict = defaultdict(list)
    for fid, u in unit_of.items():
        members[u].append(fid)
    if len(members) < MIN_AREAS:
        return []
    # one row per (using file, used file, name): everything below is counted from these
    pair_names: dict = defaultdict(set)
    for a, b, name in c.execute("SELECT DISTINCT file_id, to_file, to_name FROM refs WHERE to_file IS NOT NULL"
                                " AND file_id != to_file"):
        if a in unit_of and b in unit_of:
            pair_names[(a, b)].add(name)
    users: dict = defaultdict(set)
    for (a, b) in pair_names:
        users[b].add(unit_of[a])
    # a file used from many units is a building block: it says nothing about what belongs together
    shared = {b for b, us in users.items() if len(us) > max(6, 0.03 * len(members))}
    edges: dict = defaultdict(float)
    for (a, b), names in pair_names.items():
        ua, ub = unit_of[a], unit_of[b]
        if ua != ub and b not in shared:
            edges[(ua, ub) if ua < ub else (ub, ua)] += math.log2(1 + len(names))
    for key in edges:        # two large folders are not joined just for being large
        edges[key] /= math.sqrt(len(members[key[0]]) * len(members[key[1]]))
    by_parent: dict = defaultdict(list)
    for u in members:
        parent = os.path.dirname(_folder(u))
        if parent:
            by_parent[parent].append(u)
    for sibs in by_parent.values():       # folders next to each other belong together a little
        sibs.sort()
        for i, u in enumerate(sibs):
            for v in sibs[i + 1:]:
                edges[(u, v)] += 0.15
    # an area that is one folder says nothing the folder layout does not: aim for three folders or more each
    most = max(MIN_AREAS, min(MAX_AREAS, len(members) // 3))
    groups: list = []
    for res in RESOLUTIONS:
        groups = [g for g in louvain(list(members), edges, res) if sum(len(members[u]) for u in g) >= UNIT_MIN]
        if len(groups) <= most:
            break
    if len(groups) < MIN_AREAS:
        return []
    groups.sort(key=lambda g: (-sum(len(members[u]) for u in g), g[0]))
    groups = groups[:most]
    area_of = {fid: k for k, g in enumerate(groups) for u in g for fid in members[u]}
    # the names that say what an area is about: defined in it and used by the most files of it
    inside: dict = defaultdict(set)
    for (a, b), names in pair_names.items():
        k = area_of.get(a)
        if k is not None and area_of.get(b) == k:
            for name in names:
                inside[(k, b, name)].add(a)
    ranked: dict = defaultdict(list)
    for (k, b, name), using in inside.items():
        ranked[k].append((-len(using), paths[b], name, b))
    out = []
    marks = ",".join("?" * len(_KINDS))
    for k, g in enumerate(groups):
        keys: list = []
        for _n, _p, name, fid in sorted(ranked[k])[:60]:
            row = c.execute(f"SELECT name FROM symbols WHERE file_id=? AND qname=? AND exported=1 AND parent=''"
                            f" AND kind IN ({marks}) LIMIT 1", (fid, name) + _KINDS).fetchone()
            if row and row[0] not in keys:
                keys.append(row[0])
                if len(keys) == 8:
                    break
        if len(keys) < 5:                 # little is used inside the area: its most used names anywhere
            ids = [fid for u in g for fid in members[u]][:400]
            for row in c.execute(f"SELECT name FROM symbols WHERE file_id IN ({','.join(map(str, ids))})"
                                 f" AND exported=1 AND parent='' AND kind IN ({marks})"
                                 f" ORDER BY nfiles DESC, name LIMIT 20", _KINDS):
                if row[0] not in keys:
                    keys.append(row[0])
                    if len(keys) == 8:
                        break
        folders = sorted(((_folder(u), len(members[u])) for u in g), key=lambda fn: (-fn[1], fn[0]))
        out.append({"name": rule_name(folders[:8]), "files": sum(n for _f, n in folders),
                    "folders": [[f or ".", n] for f, n in folders[:8]], "keys": keys})
    return out


# ── stored areas, and the texts made from them ─────────────────────
def load(idx: Index) -> list:
    """The stored areas of an index, in list order; [] when there are none."""
    out = []
    try:
        rows = idx.conn().execute("SELECT text FROM notes WHERE kind=? ORDER BY key", (KIND,)).fetchall()
    except Exception:
        return []
    for r in rows:
        try:
            a = json.loads(r[0])
        except ValueError:
            continue
        if isinstance(a, dict) and a.get("folders"):
            out.append(a)
    return out


def menu(areas: list, folders: int = 3) -> str:
    """The numbered list a model (or a person) chooses from: a name and its largest folders."""
    return "\n".join(f"{k}. {a.get('name') or '?'} - " + ", ".join(f for f, _n in a["folders"][:folders])
                     for k, a in enumerate(areas, 1))


def describe(areas: list) -> str:
    """The chosen areas as evidence: name, folders, key names."""
    lines = []
    for a in areas:
        line = f"- {a.get('name') or '?'} Folders: " + ", ".join(f for f, _n in a["folders"][:5]) + "."
        if a.get("keys"):
            line += " Key names: " + ", ".join(a["keys"][:5]) + "."
        lines.append(line)
    return "\n".join(lines)


def root(area: dict) -> str:
    """One folder to name an area by: what its largest folders have in common (`feature-libs/asm` for
    `feature-libs/asm/core` and `feature-libs/asm/components`), or the largest folder when that is
    nothing more telling than `libs` or `apps/web/src`."""
    folders = [f.split("/") for f, _n in area["folders"][:5]]
    if not folders:
        return ""
    common = folders[0]
    for f in folders[1:]:
        k = 0
        while k < min(len(common), len(f)) and common[k] == f[k]:
            k += 1
        common = common[:k]
    telling = len(common) > 1 and common[-1] not in _DULL     # `libs/common/src` says less than a folder in it
    return "/".join(common if telling else folders[0])

