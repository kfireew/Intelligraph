import json, os, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from mcp_drive import Server, text_of, est_tokens
S = os.environ["COMPARE_HOME"]      # work folder: tools/ (the installed tools) and cmp/ (truth and results)
truth = json.load(open(S + "/cmp/bitwarden-truth.json")); repo = truth["repo"]
srv = Server([sys.executable, os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "run.py")] + sys.argv[1:], repo, dict(os.environ, INTELLIGRAPH_HOME=S + "/gatehome6"))
tools, secs = srv.start()
print(f"started in {secs:.1f} s; {len(tools)} tools, {sum(est_tokens(json.dumps(t)) for t in tools)} tokens of tool descriptions:", [t["name"] for t in tools])
lat = []; tok = []
for u in truth["usages"]:
    t = time.time()
    txt = text_of(srv.call("tools/call", {"name": "usages", "arguments": {"symbol": u["name"]}}))
    lat.append(time.time() - t); tok.append(est_tokens(txt))
lat.sort(); tok.sort()
print(txt[:300])
print('latency median %.2f s, max %.2f s; tokens median %d, avg %d, p90 %d, max %d; memory %d MB' % (lat[144], lat[-1], tok[144], sum(tok)/288, tok[259], tok[-1], srv.rss_mb()))
srv.p.terminate()
