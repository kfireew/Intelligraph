import os, sys, threading, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from mcp_drive import Server, text_of
import psutil
S = os.environ["COMPARE_HOME"]      # work folder: tools/ (the installed tools) and cmp/ (truth and results)
srv = Server([S + "/tools/cbm/node_modules/codebase-memory-mcp/bin/codebase-memory-mcp"], S, dict(os.environ, HOME=S + "/tools/cbm/home"))
srv.start()
peak = [0]; stop = [False]
def poll():
    while not stop[0]:
        tot = 0
        for p in psutil.process_iter(["name", "memory_info"]):
            try:
                if "codebase-memory" in (p.info["name"] or ""):
                    tot += p.info["memory_info"].rss
            except Exception:
                pass
        peak[0] = max(peak[0], tot); time.sleep(0.5)
threading.Thread(target=poll, daemon=True).start()
t = time.time()
r = srv.call("tools/call", {"name": "index_repository", "arguments": {"repo_path": sys.argv[1]}}, timeout=3000)
txt = text_of(r)
stop[0] = True
print(f"indexed in {time.time()-t:.1f} s, peak memory {peak[0]/1e6:.0f} MB | ...{txt[-260:]}")
srv.p.terminate()
