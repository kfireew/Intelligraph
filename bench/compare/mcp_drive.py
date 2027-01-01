"""Drive an MCP stdio server: list its tools, then call one tool per benchmark symbol.
usage: mcp_drive.py <truth.json> <out-prefix> <limit> -- <server command...>   (tool call built by build_call below)"""
import json, os, subprocess, sys, threading, time, queue
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from intelligraph.textutil import est_tokens          # noqa: F401  (used by the scripts that import this)
import psutil

class Server:
    def __init__(self, cmd, cwd, env=None):
        self.p = subprocess.Popen(cmd, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=open(os.environ.get("MCP_STDERR", "/dev/null"), "w"))
        self.q = queue.Queue(); self.n = 0
        threading.Thread(target=self._read, daemon=True).start()
    def _read(self):
        for line in self.p.stdout:
            line = line.strip()
            if line.startswith(b"{"):
                try:
                    self.q.put(json.loads(line))
                except ValueError:
                    pass
    def send(self, method, params=None, notify=False):
        msg = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        if not notify:
            self.n += 1; msg["id"] = self.n
        self.p.stdin.write((json.dumps(msg) + "\n").encode()); self.p.stdin.flush()
        return msg.get("id")
    def call(self, method, params=None, timeout=600):
        i = self.send(method, params)
        end = time.time() + timeout
        while time.time() < end:
            try:
                m = self.q.get(timeout=1)
            except queue.Empty:
                if self.p.poll() is not None:
                    raise RuntimeError("server exited")
                continue
            if m.get("id") == i:
                return m
        raise TimeoutError(method)
    def rss_mb(self):
        try:
            me = psutil.Process(self.p.pid)
            return round(sum(x.memory_info().rss for x in [me] + me.children(recursive=True)) / 1e6)
        except psutil.Error:
            return 0
    def start(self):
        t = time.time()
        self.call("initialize", {"protocolVersion": "2024-11-05", "capabilities": {},
                                 "clientInfo": {"name": "bench", "version": "1"}})
        self.send("notifications/initialized", {}, notify=True)
        tools = self.call("tools/list", {})["result"]["tools"]
        return tools, time.time() - t

def text_of(reply):
    if "error" in reply:
        return "ERROR " + json.dumps(reply["error"])[:300]
    return "\n".join(c.get("text", "") for c in reply["result"].get("content", []))
