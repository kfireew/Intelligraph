"""Line-level: a SCIP index against the TypeScript language-service truth used by bench/eval_refs.py.
usage: scip_lines.py <index.scip> <repo> <oracle.json>"""
import json, os, re, sys

def varint(b, i):
    x = s = 0
    while True:
        c = b[i]; i += 1
        x |= (c & 0x7F) << s
        if c < 0x80:
            return x, i
        s += 7

def fields(b, i, end):
    while i < end:
        key, i = varint(b, i)
        f, w = key >> 3, key & 7
        if w == 0:
            v, i = varint(b, i); yield f, v
        elif w == 2:
            n, i = varint(b, i); yield f, (i, i + n); i += n
        elif w == 1:
            i += 8
        else:
            i += 4

data = open(sys.argv[1], "rb").read()
repo = sys.argv[2]
occ = {}      # symbol -> set("path:line")
defs = {}     # path -> [(symbol, line)]
for f, v in fields(data, 0, len(data)):
    if f != 2:
        continue
    path = None; occs = []
    for g, w in fields(data, *v):
        if g == 1:
            path = data[w[0]:w[1]].decode()
        elif g == 2:
            occs.append(w)
    for a, e in occs:
        sym = None; roles = 0; line = -1
        for h, x in fields(data, a, e):
            if h == 2:
                sym = data[x[0]:x[1]].decode()
            elif h == 3:
                roles = x
            elif h == 1 and isinstance(x, tuple):
                line, _ = varint(data, x[0])
        if not sym or sym.startswith("local "):
            continue
        if roles & 1:
            defs.setdefault(path, []).append((sym, line + 1))
        else:
            occ.setdefault(sym, set()).add(f"{path}:{line + 1}")

_imp = re.compile(r"^[ \t]*(?:import|export)\b[^;]*?\bfrom\s*['\"][^'\"]+['\"]", re.M | re.S)
_cache = {}
def import_lines(path):
    if path not in _cache:
        try:
            text = open(os.path.join(repo, path), encoding="utf-8", errors="replace").read()
        except OSError:
            text = ""
        s = set()
        for m in _imp.finditer(text):
            a = text.count("\n", 0, m.start()) + 1
            s.update(range(a, a + m.group(0).count("\n") + 1))
        _cache[path] = s
    return _cache[path]

oracle = json.load(open(sys.argv[3]))
tp = fp = fn = same = nodef = 0
for s in oracle["symbols"]:
    truth = set(s["refs"])
    name, parent = re.escape(s["name"]), re.escape(s.get("parent") or "")
    pat = re.compile((r"/" if not parent else r"[/#]" + parent + r"#") + name + r"(#|\(\)\.|\.)$")
    cands = [x for x in defs.get(s["file"], []) if pat.search(x[0])]
    if not cands:
        nodef += 1
    mine = set()
    for sym, _l in cands:
        for site in occ.get(sym, ()):
            p, l = site.rsplit(":", 1)
            if int(l) not in import_lines(p):
                mine.add(site)
    tp += len(mine & truth); fp += len(mine - truth); fn += len(truth - mine)
    same += {x.rsplit(":", 1)[0] for x in mine} == {x.rsplit(":", 1)[0] for x in truth}
print(json.dumps({"symbols": len(oracle["symbols"]), "no_definition": nodef, "file_sets_identical": same,
                  "line_precision": round(tp / (tp + fp), 3) if tp + fp else None,
                  "line_recall": round(tp / (tp + fn), 3) if tp + fn else None}))
