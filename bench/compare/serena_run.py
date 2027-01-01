import json, os, re, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from mcp_drive import Server, text_of, est_tokens
S = os.environ["COMPARE_HOME"]      # work folder: tools/ (the installed tools) and cmp/ (truth and results)
truth = json.load(open(sys.argv[1])); limit = int(sys.argv[2]); out = sys.argv[3]
repo = truth["repo"]
env = dict(os.environ, HOME=S + "/tools/serena/home")
srv = Server([S + "/tools/serena/venv/bin/serena", "start-mcp-server", "--project", repo, "--enable-web-dashboard", "false",
              "--open-web-dashboard", "false", "--tool-timeout", "600", "--agent-interface", "tools"], repo, env)
tools, secs = srv.start()
desc = sum(est_tokens(json.dumps(t)) for t in tools)
print(f"started in {secs:.1f} s; {len(tools)} tools, {desc} tokens of tool descriptions; memory {srv.rss_mb()} MB", flush=True)
print("tools:", ", ".join(t["name"] for t in tools), flush=True)
files = set(os.popen(f"git -C {repo} ls-files").read().split("\n"))
res = {}; lat = []; toks = []; errors = 0
items = (truth["usages"][:limit] if limit else truth["usages"] + truth["templates"][:120])
for k, u in enumerate(items):
    t = time.time()
    try:
        r = srv.call("tools/call", {"name": "find_referencing_symbols",
                                    "arguments": {"name_path": u["name"], "relative_path": u["path"]}}, timeout=900)
        txt = text_of(r)
    except Exception as e:
        txt = "ERROR " + repr(e)
    dt = time.time() - t
    if txt.startswith("ERROR") or '"error"' in txt[:40].lower():
        errors += 1
    lat.append(dt); toks.append(est_tokens(txt))
    found = {m for m in re.findall(r"[\w@.\-/]+\.(?:tsx?|jsx?|mjs|cjs|html)", txt.replace("\\\\", "/").replace("\\", "/")) if m in files}
    res[f'{u["path"]}::{u["name"]}'] = sorted(found)
    if k < 3 or k % 25 == 0:
        print(f"[{k}] {u['name']}: {dt:.1f} s, {toks[-1]} tok, {len(found)} files (truth {len(u.get('truth', u.get('uses')))}); memory {srv.rss_mb()} MB | {txt[:160]!r}", flush=True)
    json.dump(res, open(out, "w")); json.dump({'lat': lat, 'toks': toks, 'rss': srv.rss_mb()}, open(out + '.stats', 'w'))
lat.sort(); toks.sort()
print(json.dumps({"calls": len(lat), "errors": errors, "first_call_s": None, "median_s": round(lat[len(lat)//2], 2),
                  "max_s": round(lat[-1], 1), "median_tokens": toks[len(toks)//2], "max_tokens": toks[-1],
                  "avg_tokens": round(sum(toks)/len(toks)), "memory_mb": srv.rss_mb(), "tool_description_tokens": desc}))
srv.p.terminate()
