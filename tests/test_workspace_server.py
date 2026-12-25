import io
import json
import os
import subprocess
import sys
import time

from conftest import write_tree
from intelligraph.server import MAX_TOKENS, StdioServer, ToolHost, cap
from intelligraph.textutil import est_tokens
from intelligraph.workspace import Workspace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def rpc(server, method, params=None, mid=1):
    msg = {"jsonrpc": "2.0", "method": method, "params": params or {}}
    if mid is not None:
        msg["id"] = mid
    return server.handle(msg)


def test_workspace_reads_config_and_survives_missing_repo(shapes_repo, editor_repo):
    write_tree(editor_repo, {".intelligraph.json": json.dumps({"repos": ["../shapes", "../does-not-exist"]})})
    ws = Workspace(cwd=os.path.join(editor_repo, "src"))
    assert [i.name for i in ws.indexes] == ["editor", "shapes"]
    assert len(ws.missing) == 1
    stats = ws.build()
    assert all("error" not in s for s in stats)
    host = ToolHost(ws)
    assert "src/toolbar.ts" in host.call("usages", {"symbol": "ShapeKind"})
    assert "not found:" in host.call("map", {})


def test_tool_host_accepts_sloppy_arguments(shapes_repo):
    ws = Workspace(cwd=shapes_repo)
    ws.build()
    host = ToolHost(ws)
    assert "ShapeKind (enum)" in host.call("find", {"name": "ShapeKind"})
    assert "ShapeKind (enum)" in host.call("find", {"q": "ShapeKind", "limit": "3"})
    assert "11|" in host.call("show", {"path": "src/geometry.ts", "start_line": "11", "end_line": 12})
    assert "tests/geometry.test.ts" in host.call("usages", {"name": "area", "tests": "true"})
    assert host.call("find", {}).startswith("find: give")
    assert "unknown tool" in host.call("search_everything", {"query": "x"})


def test_output_cap():
    text = "\n".join(f"line {i} " + "x" * 60 for i in range(2000))
    out = cap(text)
    assert est_tokens(out) <= MAX_TOKENS + 30 and out.endswith("line range.")


def test_protocol_handshake_and_lists(shapes_repo):
    srv = StdioServer(lambda: Workspace(cwd=shapes_repo), stdin=io.BytesIO(), stdout=io.BytesIO())
    init = rpc(srv, "initialize", {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "t"}})
    assert init["result"]["protocolVersion"] == "2024-11-05"
    assert init["result"]["serverInfo"]["name"] == "intelligraph"
    assert rpc(srv, "initialize", {"protocolVersion": "1999-01-01"})["result"]["protocolVersion"]
    assert rpc(srv, "notifications/initialized", mid=None) is None
    tools = rpc(srv, "tools/list")["result"]["tools"]
    assert [t["name"] for t in tools] == ["find", "show", "usages", "map", "trace"]
    for t in tools:
        assert t["inputSchema"]["type"] == "object" and len(t["description"]) < 420
    assert sum(est_tokens(json.dumps(t)) for t in tools) < 1100       # the whole tool list stays small
    assert rpc(srv, "ping")["result"] == {}
    assert rpc(srv, "resources/list")["result"] == {"resources": []}
    assert rpc(srv, "prompts/list")["result"] == {"prompts": []}
    assert rpc(srv, "does/not/exist")["error"]["code"] == -32601
    assert rpc(srv, "notifications/cancelled", {"requestId": 5}, mid=None) is None


def run_server(cwd, lines, env=None, timeout=60):
    """Drive the real process over pipes; returns decoded reply objects."""
    e = dict(os.environ, PYTHONPATH=ROOT, **(env or {}))
    p = subprocess.run([sys.executable, "-m", "intelligraph", "serve"], input="".join(lines).encode("utf-8"),
                       capture_output=True, cwd=cwd, env=e, timeout=timeout)
    out = [json.loads(l) for l in p.stdout.decode("utf-8").splitlines() if l.strip()]
    return p, out


def req(mid, method, params=None):
    return json.dumps({"jsonrpc": "2.0", "id": mid, "method": method, "params": params or {}}) + "\n"


def test_stdio_end_to_end_only_json_on_stdout(shapes_repo):
    lines = [
        req(1, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}}),
        json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n",
        "this is not json\n",
        "\n",
        req(2, "tools/list"),
        req(3, "tools/call", {"name": "find", "arguments": {"query": "ShapeKind"}}),
        req(4, "tools/call", {"name": "usages", "arguments": {"symbol": "area"}}),
        req(5, "tools/call", {"name": "nope", "arguments": {}}),
        req(6, "tools/call", {"name": "show", "arguments": "not-an-object"}),
        req(7, "ping"),
    ]
    p, out = run_server(shapes_repo, lines)
    assert p.returncode == 0
    by_id = {o.get("id"): o for o in out}
    assert set(by_id) == {None, 1, 2, 3, 4, 5, 6, 7}          # None = the parse error reply
    assert by_id[None]["error"]["code"] == -32700
    assert "ShapeKind (enum) src/kinds.ts:2-5" in by_id[3]["result"]["content"][0]["text"]
    assert by_id[3]["result"]["isError"] is False
    assert "src/geometry.ts" in by_id[4]["result"]["content"][0]["text"] or "none found" in by_id[4]["result"]["content"][0]["text"]
    assert "unknown tool" in by_id[5]["result"]["content"][0]["text"]
    assert by_id[6]["result"]["content"][0]["text"]
    assert by_id[7]["result"] == {}
    assert b"[intelligraph" in p.stderr                        # diagnostics went to stderr


def test_stdio_content_length_framing(shapes_repo):
    def frame(obj):
        body = json.dumps(obj).encode("utf-8")
        return b"Content-Length: %d\r\n\r\n" % len(body) + body
    data = frame({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}) + \
        frame({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "map", "arguments": {}}})
    e = dict(os.environ, PYTHONPATH=ROOT)
    p = subprocess.run([sys.executable, "-m", "intelligraph", "serve"], input=data, capture_output=True,
                       cwd=shapes_repo, env=e, timeout=60)
    assert p.stdout.startswith(b"Content-Length: ")
    assert p.stdout.count(b"Content-Length: ") == 2 and b"repo shapes" in p.stdout


def test_server_starts_and_answers_without_any_repository(tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    p, out = run_server(str(empty), [req(1, "initialize"), req(2, "tools/call", {"name": "find", "arguments": {"query": "x"}})])
    assert p.returncode == 0 and len(out) == 2
    assert out[1]["result"]["content"][0]["text"]              # a readable message, not a crash


def test_initialize_is_fast_even_on_cold_index(shapes_repo):
    e = dict(os.environ, PYTHONPATH=ROOT)
    proc = subprocess.Popen([sys.executable, "-m", "intelligraph", "serve"], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, cwd=shapes_repo, env=e)
    try:
        t0 = time.time()
        proc.stdin.write(req(1, "initialize").encode()); proc.stdin.flush()
        line = proc.stdout.readline()
        took = time.time() - t0
        assert json.loads(line)["id"] == 1
        assert took < 3.0, f"initialize took {took:.2f}s"
        proc.stdin.write(req(2, "tools/call", {"name": "show", "arguments": {"target": "area"}}).encode()); proc.stdin.flush()
        reply = json.loads(proc.stdout.readline())
        assert "9| export function area" in reply["result"]["content"][0]["text"]
        # the agent edits a file; the next call must already see it
        path = os.path.join(shapes_repo, "src", "geometry.ts")
        src = open(path, encoding="utf-8").read()
        time.sleep(1.6)
        with open(path, "w", encoding="utf-8") as f:
            f.write("// header\n" + src)
        proc.stdin.write(req(3, "tools/call", {"name": "show", "arguments": {"target": "area"}}).encode()); proc.stdin.flush()
        reply = json.loads(proc.stdout.readline())
        assert "10| export function area" in reply["result"]["content"][0]["text"]
    finally:
        proc.stdin.close()
        proc.wait(timeout=30)
    assert proc.returncode == 0
