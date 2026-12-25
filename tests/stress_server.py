"""Long-session abuse test for the MCP server (not collected by pytest; takes about a minute).

Garbage input, 400 mixed calls, files created/edited/deleted/moved under the server, the index
deleted mid-session, two servers on one repository, and a clean exit when the client goes away.

usage: python tests/stress_server.py <path to a clone of github.com/excalidraw/excalidraw>
"""
import json, os, random, shutil, subprocess, sys, tempfile, threading, time

REPO_SRC = sys.argv[1]
RUN = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "run.py")
random.seed(7)

class Client:
    def __init__(self, cwd, home, crlf=False):
        env = dict(os.environ, INTELLIGRAPH_HOME=home)
        self.p = subprocess.Popen([sys.executable, RUN, "serve"], cwd=cwd, env=env, stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.id = 0
        self.crlf = crlf
        self.err = []
        threading.Thread(target=lambda: self.err.extend(self.p.stderr.read().decode(errors="replace").splitlines()), daemon=True).start()

    def raw(self, text):
        self.p.stdin.write(text.encode()); self.p.stdin.flush()

    def send(self, method, params=None, notify=False):
        msg = {"jsonrpc": "2.0", "method": method}
        if params is not None: msg["params"] = params
        if not notify:
            self.id += 1; msg["id"] = self.id
        self.raw(json.dumps(msg) + ("\r\n" if self.crlf else "\n"))
        return None if notify else self.id

    def read(self, want_id, timeout=60):
        t0 = time.time()
        while time.time() - t0 < timeout:
            line = self.p.stdout.readline()
            if not line:
                raise RuntimeError(f"server closed stdout (exit={self.p.poll()}) stderr tail={self.err[-5:]}")
            try:
                msg = json.loads(line)
            except ValueError:
                raise RuntimeError(f"non-JSON on stdout: {line[:200]!r}")
            for one in (msg if isinstance(msg, list) else [msg]):
                if isinstance(one, dict) and one.get("id") == want_id:
                    return one
        raise RuntimeError("timeout")

    def call(self, name, args):
        t0 = time.time()
        msg = self.read(self.send("tools/call", {"name": name, "arguments": args}))
        return msg, (time.time() - t0) * 1000

def text_of(msg):
    return "".join(c.get("text", "") for c in (msg.get("result") or {}).get("content", []))

def main():
    work = tempfile.mkdtemp(prefix="ig-stress-")
    repo = os.path.join(work, "repo"); home = os.path.join(work, "home")
    shutil.copytree(REPO_SRC, repo, symlinks=True, ignore=shutil.ignore_patterns("node_modules", ".code-review-graph", "graphify-out"))
    c = Client(repo, home, crlf=True)
    r = c.read(c.send("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "stress", "version": "0"}}))
    assert r["result"]["serverInfo"]["name"], r
    c.send("notifications/initialized", notify=True)
    tools = c.read(c.send("tools/list"))["result"]["tools"]
    names = [t["name"] for t in tools]
    print("tools:", names, "schema tokens ~", len(json.dumps(tools)) // 3)

    # symbols to play with
    first, ms = c.call("find", {"query": "restore"})
    print(f"first call (cold index build included): {ms:.0f} ms")
    syms = ["restoreElements", "App", "Scene", "mutateElement", "arrayToMap", "getFontString", "newElement", "ExcalidrawElement",
            "isTextElement", "Fonts", "does_not_exist_anywhere", "x", "", "a.b.c.d", "../../etc/passwd", "'; DROP TABLE symbols; --",
            "\u05e9\u05dc\u05d5\u05dd", "packages/excalidraw/data/restore.ts", "packages/excalidraw/data/restore.ts:1-99999", "restore.ts:-5-3", "*", "(", "[[[",
            "a" * 5000]
    lat = []; errors = 0; iserr = 0; biggest = 0
    garbage = [
        "this is not json\n", "{\n", '{"jsonrpc":"2.0"}\n', '[]\n', '\n', '   \n', '\ufeff{"jsonrpc":"2.0","id":"s1","method":"ping"}\n',
        '{"jsonrpc":"2.0","id":null,"method":"tools/call","params":null}\n',
        '{"jsonrpc":"2.0","method":"notifications/cancelled","params":{"requestId":99999}}\n',
        '{"jsonrpc":"2.0","id":"x","method":"no/such/method"}\n',
        '[{"jsonrpc":"2.0","id":"b1","method":"ping"},{"jsonrpc":"2.0","id":"b2","method":"ping"}]\n',
    ]
    for i in range(400):
        if i % 23 == 0:
            c.raw(random.choice(garbage))
        if i % 41 == 0:
            for m in ("ping", "resources/list", "prompts/list", "resources/templates/list"):
                c.read(c.send(m))
            c.send("logging/setLevel", {"level": "debug"}, notify=True)
        tool = random.choice(names + ["nope"])
        s = random.choice(syms)
        args = random.choice([
            {"query": s}, {"symbol": s}, {"target": s}, {"path": s}, {"source": s, "target": random.choice(syms)},
            {}, {"query": 5}, {"symbol": None}, {"target": ["a"]}, {"query": s, "limit": "many", "kind": 3},
            {"symbol": s, "tests": "yes", "repo": "nope"}, {"target": s, "max_lines": -1}, {"target": s, "max_lines": 10**9},
        ])
        try:
            msg, ms = c.call(tool, args)
        except RuntimeError as e:
            print("FATAL at call", i, tool, str(args)[:100], "->", e); return 1
        lat.append(ms)
        if "error" in msg: errors += 1
        elif msg["result"].get("isError"): iserr += 1
        biggest = max(biggest, len(text_of(msg)))
    lat.sort()
    print(f"400 mixed calls: protocol errors={errors} tool errors={iserr} p50={lat[200]:.0f}ms p95={lat[380]:.0f}ms max={lat[-1]:.0f}ms largest result={biggest} chars (~{biggest//3} tok)")

    # file churn: results must follow the disk
    p = os.path.join(repo, "packages", "excalidraw", "zz_stress_new.ts")
    open(p, "w").write("export function zzStressFreshSymbol(a: number) {\n  return a + 1\n}\n")
    t, _ = c.call("find", {"query": "zzStressFreshSymbol"}); assert "zz_stress_new.ts:1" in text_of(t), text_of(t)[:200]
    open(p, "w").write("// moved\n\nexport function zzStressFreshSymbol(a: number) {\n  return a + 2\n}\n")
    t, _ = c.call("show", {"target": "zzStressFreshSymbol"}); assert "a + 2" in text_of(t) and "3|" in text_of(t), text_of(t)[:200]
    os.remove(p)
    t, _ = c.call("find", {"query": "zzStressFreshSymbol"}); assert "zz_stress_new.ts" not in text_of(t), text_of(t)[:200]
    # a file that is not valid text / gigantic line / syntax garbage
    open(os.path.join(repo, "packages", "bin.ts"), "wb").write(os.urandom(200000))
    open(os.path.join(repo, "packages", "long.ts"), "w").write("export const big = '" + "x" * 3_000_000 + "'\n")
    open(os.path.join(repo, "packages", "broken.ts"), "w").write("export function ((({{{ class \n" * 2000)
    t, ms = c.call("find", {"query": "big"}); print(f"after binary/3MB-line/broken files: find ok in {ms:.0f} ms")
    # rename a directory (branch switch)
    os.rename(os.path.join(repo, "packages", "math"), os.path.join(repo, "packages", "maths"))
    t, ms = c.call("usages", {"symbol": "clamp"}); assert "packages/maths/" in text_of(t) or "no " in text_of(t).lower(), text_of(t)[:300]
    print(f"directory rename picked up in {ms:.0f} ms:", text_of(t).splitlines()[0][:110])
    # the index file disappears under the server
    for root, _, files in os.walk(home):
        for f in files:
            if f.endswith(".db") or "-wal" in f or "-shm" in f:
                os.remove(os.path.join(root, f))
    t, ms = c.call("find", {"query": "restoreElements"})
    ok = "restore.ts" in text_of(t)
    print(f"index deleted mid-session: recovered={ok} in {ms:.0f} ms" + ("" if ok else "  -> " + text_of(t)[:200]))

    # second server on the same repository at the same time
    c2 = Client(repo, home)
    c2.read(c2.send("initialize", {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "b", "version": "0"}}))
    fails = []
    def hammer(cl, tag):
        for i in range(120):
            try:
                m, _ = cl.call(random.choice(["find", "usages", "show"]), {"query": "restoreElements", "symbol": "mutateElement", "target": "arrayToMap"})
                if "error" in m or m["result"].get("isError"): fails.append((tag, text_of(m)[:120] or str(m)[:120]))
            except Exception as e:
                fails.append((tag, repr(e)[:200])); return
            if i % 30 == 0:
                open(os.path.join(repo, "packages", f"churn_{tag}.ts"), "w").write(f"export const churn{tag}{i} = {i}\n")
    th = [threading.Thread(target=hammer, args=(c, "A")), threading.Thread(target=hammer, args=(c2, "B"))]
    [t.start() for t in th]; [t.join() for t in th]
    print("two servers, 240 interleaved calls with writes: failures =", len(fails), fails[:3])

    # clean shutdown when the client goes away
    for cl in (c, c2):
        cl.p.stdin.close()
        try:
            code = cl.p.wait(timeout=10)
        except subprocess.TimeoutExpired:
            code = "HUNG"; cl.p.kill()
        print("exit after stdin closed:", code, "| stderr lines:", len(cl.err), "| tracebacks:", sum("Traceback" in l for l in cl.err))
    for l in [l for l in c.err if "Traceback" in l or "Error" in l][:6]: print("   stderr:", l[:200])
    shutil.rmtree(work, ignore_errors=True)
    return 0

sys.exit(main())
