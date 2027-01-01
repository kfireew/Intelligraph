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


def test_file_created_moments_ago_is_found_on_the_next_call(shapes_repo):
    """An agent writes a file and looks its symbol up straight away, inside the re-scan interval."""
    ws = Workspace(shapes_repo)
    ws.build()
    ws._ready.set()
    host = ToolHost(ws)
    assert "ShapeKind" in host.call("find", {"query": "ShapeKind"})     # a scan has just happened
    with open(os.path.join(shapes_repo, "src", "fresh.ts"), "w", encoding="utf-8") as f:
        f.write("export function justWritten(n: number) {\n  return n * 2\n}\n")
    out = host.call("find", {"query": "justWritten"})
    assert "src/fresh.ts:1" in out, out
    assert "n * 2" in host.call("show", {"target": "justWritten"})
    os.remove(os.path.join(shapes_repo, "src", "fresh.ts"))
    assert "fresh.ts" not in host.call("find", {"query": "justWritten"})


def test_moved_directory_is_followed_on_the_next_call(shapes_repo):
    """A branch switch or a rename moves files; answers must not quote paths that are gone."""
    ws = Workspace(shapes_repo)
    ws.build()
    ws._ready.set()
    host = ToolHost(ws)
    assert "src/geometry.ts" in host.call("usages", {"symbol": "area", "tests": True})
    os.rename(os.path.join(shapes_repo, "src"), os.path.join(shapes_repo, "lib"))
    for tool, args in (("usages", {"symbol": "area", "tests": True}), ("show", {"target": "area"}),
                       ("find", {"query": "area"}), ("trace", {"source": "area"})):
        out = host.call(tool, args)
        assert "lib/geometry.ts" in out and "src/geometry.ts" not in out, (tool, out)


def _index_files(ws):
    base = ws.indexes[0].db_path
    return [base + sfx for sfx in ("", "-wal", "-shm") if os.path.exists(base + sfx)]


def test_index_deleted_under_a_running_server_is_rebuilt(shapes_repo):
    """The index is a cache in the user's home; clearing it must not break a session."""
    ws = Workspace(shapes_repo)
    ws.build()
    ws._ready.set()
    host = ToolHost(ws)
    assert "ShapeKind (enum)" in host.call("find", {"query": "ShapeKind"})
    for path in _index_files(ws):
        os.remove(path)
    assert "ShapeKind (enum)" in host.call("find", {"query": "ShapeKind"})
    assert "src/geometry.ts" in host.call("usages", {"symbol": "area", "tests": True})


def test_damaged_index_file_is_replaced(shapes_repo):
    ws = Workspace(shapes_repo)
    ws.build()
    ws._ready.set()
    host = ToolHost(ws)
    path = ws.indexes[0].db_path
    for idx in ws.indexes:
        idx.close()
    for extra in _index_files(ws)[1:]:
        os.remove(extra)
    with open(path, "r+b") as f:            # scribble over the middle of the file
        f.seek(4096)
        f.write(os.urandom(64 * 1024))
    assert "ShapeKind (enum)" in host.call("find", {"query": "ShapeKind"})
    # and a server that starts on a file that is not a database at all
    for idx in ws.indexes:
        idx.close()
    with open(path, "wb") as f:
        f.write(b"this is not an sqlite file" * 100)
    ws2 = Workspace(shapes_repo)
    ws2.build()
    assert "ShapeKind (enum)" in ToolHost(ws2).call("find", {"query": "ShapeKind"})


def test_a_long_rescan_does_not_block_the_call(shapes_repo, monkeypatch):
    """After a branch switch a re-check can be a full re-index; the tool must still answer promptly."""
    from intelligraph import workspace as wsmod
    ws = Workspace(shapes_repo)
    ws.build()
    ws._ready.set()
    host = ToolHost(ws)
    real = ws._build_one

    def slow(idx, *a, **k):
        idx.build_state.update(phase="scanning", done=3, total=900)
        time.sleep(1.5)
        out = real(idx, *a, **k)
        idx.build_state.update(phase="idle")
        return out

    monkeypatch.setattr(ws, "_build_one", slow)
    monkeypatch.setattr(wsmod, "INLINE_WAIT_S", 0.2)
    t0 = time.time()
    out = host.call("find", {"query": "noSuchSymbolAnywhere"})       # a miss forces a re-check
    assert time.time() - t0 < 1.0
    assert ws.building()
    out = host.call("find", {"query": "ShapeKind"})                  # answered from the last complete state
    assert "ShapeKind (enum)" in out and "indexing" in out
    ws._thread.join(5)
    assert "indexing" not in host.call("find", {"query": "ShapeKind"})
