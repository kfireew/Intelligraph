import json, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from mcp_drive import Server, text_of
S = os.environ["COMPARE_HOME"]      # work folder: tools/ (the installed tools) and cmp/ (truth and results)
truth = json.load(open("bitwarden-truth.json")); base = json.load(open("cbm-all.json"))
repo = truth["repo"]; project = os.environ["CBM_PROJECT"]
srv = Server([S + "/tools/cbm/node_modules/codebase-memory-mcp/bin/codebase-memory-mcp"], S, dict(os.environ, HOME=S + "/tools/cbm/home"))
srv.start()
files = set(os.popen(f"git -C {repo} ls-files").read().split("\n"))
out = {}; cache = {}
for u in truth["usages"] + truth["templates"]:
    p = u["path"]
    if p not in cache:
        q = "MATCH (a)-[r:IMPORTS]->(b) WHERE b.file_path = '%s' RETURN DISTINCT a.file_path AS f" % p
        txt = text_of(srv.call("tools/call", {"name": "query_graph", "arguments": {"project": project, "query": q, "max_rows": 5000}}))
        cache[p] = {l.strip() for l in txt.split("\n") if l.strip() in files}
    k = f'{p}::{u["name"]}'
    out[k] = sorted(set(base.get(k, [])) | cache[p])
json.dump(out, open("cbm-generous.json", "w"))
srv.p.terminate()
