"""Prototype: areas = feature folders, joined across the tree where they reference each other (no model).
Needs networkx (for the grouping step only); the index itself is read as it is.
usage: build_areas.py <repo> <intelligraph-home> <out.json>"""
import json, math, os, re, sys, time, collections
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
repo, home, out = sys.argv[1:4]
os.environ["INTELLIGRAPH_HOME"] = home
from intelligraph.workspace import Workspace
import networkx as nx

MAXU = int(os.environ.get("UNIT_MAX", "60"))      # a folder with more files than this is looked into
MINU = 5
t0 = time.time()
ws = Workspace(repo, use_config=False); ws.build()
idx = ws.indexes[0]; c = idx.conn()
files = {r["id"]: r["path"] for r in c.execute(
    "SELECT id, path FROM files WHERE role != 1 AND lang IN ('ts','tsx','js','jsx','py','html') AND path NOT LIKE '%.d.ts' AND path NOT LIKE '%.config.%'")}
# 1. units: the deepest folders that are still worth a line
tree = collections.defaultdict(lambda: [0, set()])           # dir -> [files below, child dirs]
for p in files.values():
    parts = p.split("/")[:-1]
    for d in range(len(parts) + 1):
        key = "/".join(parts[:d])
        tree[key][0] += 1
        if d < len(parts):
            tree[key][1].add("/".join(parts[:d + 1]))
units = []
def walk(d):
    n, kids = tree[d]
    big = [k for k in kids if tree[k][0] >= MINU]
    if n <= MAXU or not big:
        units.append(d); return
    for k in big:
        walk(k)
    if n - sum(tree[k][0] for k in big) >= MINU:
        units.append(d + "/*")                                 # what is left directly in this folder
walk("")
names = {(u[:-2] if u.endswith("/*") else u): u for u in units}
def unit_of(path):
    d = os.path.dirname(path)
    while True:
        if d in names:              # the nearest folder that is a unit ("x/*" = what lies directly in x)
            return names[d]
        if not d:
            return None
        d = os.path.dirname(d)
uof = {i: unit_of(p) for i, p in files.items()}
members = collections.defaultdict(list)
for i, u in uof.items():
    if u is not None:
        members[u].append(i)
# 2. references between units, without the building blocks everything uses
pairs = collections.Counter()
for r in c.execute("SELECT file_id, to_file, COUNT(DISTINCT to_name) n FROM refs WHERE to_file IS NOT NULL"
                   " AND file_id != to_file GROUP BY file_id, to_file"):
    if r[0] in uof and r[1] in uof:
        pairs[(r[0], r[1])] = r[2]
users = collections.defaultdict(set)                           # target file -> units that use it
for (a, b) in pairs:
    users[b].add(uof[a])
shared = {b for b, us in users.items() if len(us) > max(6, 0.03 * len(members))}
G = nx.Graph(); G.add_nodes_from(members)
flow = collections.Counter()
for (a, b), n in pairs.items():
    ua, ub = uof[a], uof[b]
    if ua and ub and ua != ub:
        flow[(ua, ub)] += 1
        if b not in shared:
            w = math.log2(1 + n)
            G.add_edge(ua, ub, weight=G.get_edge_data(ua, ub, {}).get("weight", 0) + w)
# normalise by size, so that two large folders are not joined just for being large
for a, b, d in G.edges(data=True):
    d["weight"] = d["weight"] / math.sqrt(len(members[a]) * len(members[b]))
# folders next to each other belong together a little
for u in members:
    par = os.path.dirname(u.rstrip("/*"))
    for v in members:
        if u < v and os.path.dirname(v.rstrip("/*")) == par and par:
            G.add_edge(u, v, weight=G.get_edge_data(u, v, {}).get("weight", 0) + 0.15)
comms = nx.community.louvain_communities(G, weight="weight", resolution=float(os.environ.get("RES", "2.0")), seed=7)
comms = sorted(comms, key=lambda s: -sum(len(members[u]) for u in s))
area_of = {u: k for k, s in enumerate(comms) for u in s}
link = collections.Counter()
for (ua, ub), n in flow.items():
    if area_of[ua] != area_of[ub]:
        link[(area_of[ua], area_of[ub])] += n
areas = []
for k, s in enumerate(comms):
    ids = [i for u in s for i in members[u]]
    if len(ids) < MINU:
        continue
    idl = ",".join(map(str, ids))
    # the names that say what the area is about: used inside it, and not the shared building blocks
    rows = c.execute(f"SELECT s.name, s.kind, s.doc, f.path, COUNT(DISTINCT r.file_id) inside FROM symbols s"
                     f" JOIN files f ON f.id=s.file_id LEFT JOIN refs r ON r.to_file=s.file_id AND r.to_name=s.qname"
                     f" AND r.file_id IN ({idl}) WHERE s.file_id IN ({idl}) AND s.exported=1 AND s.parent=''"
                     f" AND s.layer='scan' AND s.kind IN ('class','function','interface','type','enum','const')"
                     f" GROUP BY s.id ORDER BY inside DESC, s.nfiles DESC LIMIT 40").fetchall()
    seen, syms = set(), []
    for r in rows:
        if r["name"] not in seen and len(syms) < 10:
            seen.add(r["name"]); syms.append({"name": r["name"], "kind": r["kind"],
                                               "doc": " ".join((r["doc"] or "").split())[:160], "path": r["path"]})
    dirs = sorted(((len(members[u]), u) for u in s), reverse=True)
    # a name by rule: the three words that most of the area's files have in their folder path
    cnt = collections.Counter()
    for n, u in dirs:
        for w in set(re.split(r"[/\-_.* ]+", u)) - {"", "src", "app", "libs", "apps", "lib", "common", "ts"}:
            cnt[w] += n
    rule_name = " / ".join(w for w, _n in sorted(cnt.items(), key=lambda kv: (-kv[1], kv[0]))[:3])
    areas.append({"id": k, "files": len(ids), "dirs": [[u, n] for n, u in dirs], "symbols": syms,
                  "rule_name": rule_name, "model_name": rule_name, "model_does": "",
                  "uses": [b for _n, b in sorted(((n, b) for (a, b), n in link.items() if a == k), reverse=True)[:4]],
                  "used_by": [a for _n, a in sorted(((n, a) for (a, b), n in link.items() if b == k), reverse=True)[:4]]})
json.dump({"repo": os.path.basename(repo), "files": len(files), "units": len(members), "areas": areas,
           "seconds": round(time.time() - t0, 1)}, open(out, "w"), indent=1)
print(f"{len(files)} files -> {len(members)} folders -> {len(areas)} areas; {len(shared)} shared files left out of the grouping; {time.time()-t0:.1f} s")
for a in areas[:int(os.environ.get("SHOW", "30"))]:
    print(f"  #{a['id']} {a['files']} files | {', '.join(f'{d} ({n})' for d, n in a['dirs'][:4])}{' …' if len(a['dirs']) > 4 else ''} | {', '.join(s['name'] for s in a['symbols'][:5])}")
