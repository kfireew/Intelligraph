"""Dump the benchmark's sample and truth for one repository, so any tool can be scored against it.
usage: truth.py <repo> <intelligraph-home> <out.json>"""
import json, os, re, sys
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(HERE))); sys.path.insert(0, os.path.dirname(HERE))
import large_repo as L

repo, home, out = sys.argv[1:4]
ws, st, secs = L.open_workspace(repo, home, True)
idx, eng = ws.indexes[0], ws.engine
sample, pool = L.sample_symbols(idx, 300, 11)
usages = []
for r in sample:
    truth = L.using_files(repo, r["name"], r["path"])
    if truth:
        usages.append({"name": r["name"], "path": r["path"], "line": r["line"], "kind": r["kind"],
                       "truth": sorted(truth), "ours": sorted(L.reported_files(eng, idx, r) - {r["path"]})})

# template truth, as in large_repo.measure_templates
files = [p for p in L.sh(["git", "ls-files", "*.ts", "*.html"], repo).split("\n") if p]
comp, owner_of = {}, {}
for f in files:
    if not f.endswith(".ts") or f.endswith((".spec.ts", ".stories.ts", ".d.ts")):
        continue
    text = open(os.path.join(repo, f), encoding="utf-8", errors="replace").read()
    if "@Component" not in text:
        continue
    for m in L._COMPONENT.finditer(text):
        sel = L._SELECTOR.search(m.group(1))
        if sel:
            for part in sel.group(1).split(","):
                part = part.strip()
                if re.fullmatch(r"[a-z][\w-]*", part):
                    comp.setdefault(part, []).append((m.group(2), f))
        url = re.search(r"\btemplateUrl\s*:\s*[\"'`]([^\"'`]+)[\"'`]", m.group(1))
        if url:
            owner_of[os.path.normpath(os.path.join(os.path.dirname(f), url.group(1))).replace("\\", "/")] = f
uses = {}
for f in files:
    if f.endswith((".spec.ts", ".stories.ts", ".d.ts")):
        continue
    text = open(os.path.join(repo, f), encoding="utf-8", errors="replace").read()
    if f.endswith(".ts"):
        if "template:" not in text:
            continue
        text = "\n".join(m.group(1) for m in re.finditer(r"\btemplate\s*:\s*`([^`]*)`", text))
    for t in set(L._TAG.findall(text)):
        if t in comp and len(comp[t]) == 1:
            uses.setdefault(t, set()).add(f)
templates = []
c = idx.conn()
for sel, tfiles in sorted(uses.items()):
    cls, deff = comp[sel][0]
    row = c.execute("SELECT s.*, f.path FROM symbols s JOIN files f ON f.id=s.file_id WHERE s.name=? AND f.path=?",
                    (cls, deff)).fetchone()
    got = L.reported_files(eng, idx, row) if row else set()
    pairs = []
    for tf in sorted(tfiles):
        own = tf if tf.endswith(".ts") else owner_of.get(tf, tf[:-5] + ".ts")
        if own != deff:
            pairs.append([tf, own])
    if pairs:
        templates.append({"selector": sel, "name": cls, "path": deff, "line": row["line"] if row else 0,
                          "uses": pairs, "ours": sorted(got)})
json.dump({"repo": repo, "usages": usages, "templates": templates}, open(out, "w"))
print(len(usages), "symbols,", sum(len(u["truth"]) for u in usages), "using files;",
      len(templates), "components,", sum(len(t["uses"]) for t in templates), "template uses")
