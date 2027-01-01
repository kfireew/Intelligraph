"""Read a SCIP index (protobuf wire format, no library) and answer the benchmark's questions from it.
usage: scip_read.py <index.scip> <truth.json> <out-tool.json>"""
import json, re, sys, time

def varint(b, i):
    x = s = 0
    while True:
        c = b[i]; i += 1
        x |= (c & 0x7F) << s
        if c < 0x80:
            return x, i
        s += 7

def fields(b, i=0, end=None):
    end = len(b) if end is None else end
    while i < end:
        key, i = varint(b, i)
        f, w = key >> 3, key & 7
        if w == 0:
            v, i = varint(b, i); yield f, v
        elif w == 2:
            n, i = varint(b, i); yield f, (i, i + n); i += n
        elif w == 1:
            i += 8
        elif w == 5:
            i += 4
        else:
            raise ValueError(w)

t0 = time.time()
data = open(sys.argv[1], "rb").read()
uses = {}        # symbol -> set(paths) where it occurs
defs = {}        # (path, symbol) -> line of the definition occurrence
ndocs = nocc = 0
for f, v in fields(data):
    if f != 2:
        continue
    ndocs += 1
    path = None; occs = []
    a, e = v
    for g, w in fields(data, a, e):
        if g == 1:
            path = data[w[0]:w[1]].decode()
        elif g == 2:
            occs.append(w)
    for a2, e2 in occs:
        sym = None; roles = 0; line = -1
        for h, x in fields(data, a2, e2):
            if h == 2:
                sym = data[x[0]:x[1]].decode()
            elif h == 3:
                roles = x
            elif h == 1 and isinstance(x, tuple):
                line, _ = varint(data, x[0])
        nocc += 1
        if not sym or sym.startswith("local "):
            continue
        uses.setdefault(sym, set()).add(path)
        if roles & 1:
            defs[(path, sym)] = line + 1
print(f"{ndocs} documents, {nocc} occurrences, {len(uses)} symbols, read in {time.time()-t0:.0f} s", file=sys.stderr)

by_path = {}
for (path, sym), line in defs.items():
    by_path.setdefault(path, []).append((sym, line))
truth = json.load(open(sys.argv[2]))
out = {}; nodef = 0
for item in truth["usages"] + truth["templates"]:
    name, path = item["name"], item["path"]
    pat = re.compile(r"/" + re.escape(name) + r"(#|\(\)\.|\.)$")
    cands = [(s, l) for s, l in by_path.get(path, []) if pat.search(s)]
    if not cands:
        nodef += 1
        continue
    files = set()
    for s, _l in cands:
        files |= uses[s]
    out[f"{path}::{name}"] = sorted(files - {path})
json.dump(out, open(sys.argv[3], "w"))
print(f"{len(out)} of {len(truth['usages']) + len(truth['templates'])} symbols have a definition in the index; {nodef} do not", file=sys.stderr)
