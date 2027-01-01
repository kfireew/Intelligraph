"""Score a tool: score.py <truth.json> <tool.json>   (tool.json: {"<path>::<name>": [files that use it]})
"ours" scores the files Intelligraph itself reported, stored in the truth file."""
import json, sys
t = json.load(open(sys.argv[1]))
tool = None if sys.argv[2] == "ours" else json.load(open(sys.argv[2]))
def got(item):
    if tool is None:
        return set(item["ours"])
    return set(tool.get(f'{item["path"]}::{item["name"]}', [])) - {item["path"]}
n = found = perfect = extra = answered = 0
for u in t["usages"]:
    g, truth = got(u), set(u["truth"])
    n += len(truth); found += len(g & truth); perfect += g >= truth; extra += len(g - truth); answered += bool(g)
tn = tl = 0
for c in t["templates"]:
    g = got(c) | ({c["path"]} if False else set())
    for tf, own in c["uses"]:
        tn += 1; tl += (tf in g or own in g)
print(json.dumps({"symbols": len(t["usages"]), "symbols_answered": answered, "using_files": n, "found": found,
                  "share": round(found / n, 4), "symbols_with_every_file": perfect, "extra_files": extra,
                  "template_uses": tn, "template_listed": tl, "template_share": round(tl / tn, 4) if tn else None}))
