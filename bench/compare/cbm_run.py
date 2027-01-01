import json, os, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from mcp_drive import Server, text_of, est_tokens
S = os.environ["COMPARE_HOME"]      # work folder: tools/ (the installed tools) and cmp/ (truth and results)
truth = json.load(open(sys.argv[1])); limit = int(sys.argv[2]); out = sys.argv[3]
repo = truth["repo"]; project = sys.argv[4]
env = dict(os.environ, HOME=S + "/tools/cbm/home")
srv = Server([S + "/tools/cbm/node_modules/codebase-memory-mcp/bin/codebase-memory-mcp"], S, env)
tools, secs = srv.start()
files = set(os.popen(f"git -C {repo} ls-files").read().split("\n"))
items = truth["usages"][:limit] if limit else truth["usages"] + truth["templates"]
res = {}; lat = []; nodef = 0; kinds = {}
nat_tok = []; nat_lat = []
for k, u in enumerate(items):
    q = ("MATCH (a)-[r]->(b) WHERE b.name = '%s' AND b.file_path = '%s' "
         "RETURN DISTINCT type(r) AS t, a.file_path AS f" % (u["name"], u["path"]))
    t = time.time()
    r = srv.call("tools/call", {"name": "query_graph", "arguments": {"project": project, "query": q, "max_rows": 5000}})
    txt = text_of(r); lat.append(time.time() - t)
    found = set()
    for line in txt.split("\n"):
        parts = line.split()
        if len(parts) >= 2 and parts[-1] in files and not parts[0].startswith(("DEFINES", "CONTAINS", "SIMILAR", "SEMANTIC")):
            found.add(parts[-1]); kinds[parts[0]] = kinds.get(parts[0], 0) + 1
    if "rows: 0" in txt[:20] or not txt.strip():
        nodef += 1
    res[f'{u["path"]}::{u["name"]}'] = sorted(found)
    if k < 60:       # what an agent would naturally call: who calls / uses X
        t = time.time()
        r = srv.call("tools/call", {"name": "trace_path", "arguments": {"project": project, "function_name": u["name"], "direction": "inbound"}})
        a = text_of(r); nat_lat.append(time.time() - t); nat_tok.append(est_tokens(a))
        if k < 2:
            print("trace_path:", a[:700].replace("\n", " | "), flush=True)
    if k < 2 or k % 100 == 0:
        print(f"[{k}] {u['name']}: {lat[-1]:.2f} s, {len(found)} files (truth {len(u.get('truth', u.get('uses')))}) | {txt[:200]!r}", flush=True)
json.dump(res, open(out, "w"))
lat.sort(); nat_tok.sort()
print(json.dumps({"calls": len(lat), "no_rows": nodef, "median_s": round(lat[len(lat)//2], 3), "max_s": round(lat[-1], 2),
                  "edge_kinds": kinds, "memory_mb": srv.rss_mb(),
                  "trace_path_tokens_median": nat_tok[len(nat_tok)//2], "trace_path_tokens_max": nat_tok[-1],
                  "trace_path_tokens_avg": round(sum(nat_tok)/len(nat_tok)), "trace_path_median_s": round(sorted(nat_lat)[len(nat_lat)//2], 2)}))
srv.p.terminate()
