"""MCP server over stdio, standard library only.

Design rules (each one answers a failure of the previous server):

* The `initialize` reply is sent before any index work starts; indexing runs
  on a background thread. A cold start can never time the client out.
* Nothing but JSON-RPC ever reaches stdout. Diagnostics go to stderr and
  `~/.intelligraph/logs/server.log`.
* The server has no network dependency and nothing optional to import. If a
  repository is missing or a build fails, tools say so in one line and keep
  working for the rest.
* A tool call never raises to the client: errors come back as a short text
  result so a small model can read them and move on.
* Every result is capped (INTELLIGRAPH_MAX_TOKENS, default 1400 tokens).
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import threading
import time
import traceback

from . import __version__
from .textutil import est_tokens
from .workspace import Workspace, log

PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
MAX_TOKENS = int(os.environ.get("INTELLIGRAPH_MAX_TOKENS", "1400") or 1400)
FIRST_BUILD_WAIT_S = float(os.environ.get("INTELLIGRAPH_BUILD_WAIT", "20") or 20)

INSTRUCTIONS = (
    "Code index for this project. Prefer these tools to grep and whole-file reads: "
    "find (locate a symbol/file/words) → show (read just that symbol or line range) → "
    "usages (every place a symbol is used; run before changing or removing it). "
    "map gives the layout; trace follows calls. Locations are path:start-end and can be passed "
    "to show or to your file reader. Results are always current with the files on disk."
)

_REPO = {"type": "string", "description": "Optional repository name when several are connected (see map)."}

TOOLS = [
    {
        "name": "find",
        "description": (
            "Search the code index. `query` is a symbol name (createStore, App.render), a file name, "
            "or a few plain words describing what you look for. Returns definitions as path:start-end "
            "with signatures; falls back to a text search. Use before grep or reading files."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Symbol name, file name, or a few words."},
                "kind": {"type": "string", "description": "Optional filter: function, class, type, interface, enum, const."},
                "repo": _REPO,
            },
            "required": ["query"],
        },
    },
    {
        "name": "show",
        "description": (
            "Print source for one target: a symbol name (prints its body), `path:120-160` (prints those lines), "
            "or a file path (prints its outline: symbols with line ranges). Much cheaper than reading a whole file."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "target": {"type": "string", "description": "Symbol name, path:start-end, or file path."},
                "max_lines": {"type": "integer", "description": "Optional line limit (default 80)."},
                "repo": _REPO,
            },
            "required": ["target"],
        },
    },
    {
        "name": "usages",
        "description": (
            "Every place a symbol is used, grouped by file with line numbers and the enclosing function. "
            "Run before changing, renaming or deleting a function, type, enum or constant. Marks the lines "
            "that must be updated when a union/enum gains or loses a value. Includes other connected repositories."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string", "description": "Symbol name, e.g. ToolType or Scene.mutateElement."},
                "tests": {"type": "boolean", "description": "Also list test files (default false: only counted)."},
                "repo": _REPO,
            },
            "required": ["symbol"],
        },
    },
    {
        "name": "map",
        "description": (
            "Orientation. No path: repository layout, packages, most-used symbols and connected repositories. "
            "A directory: its files with their main symbols. A file: its outline. "
            "`areas`: the repository's parts by feature - use it when you look for a feature and have no name."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Optional directory or file path, or `areas`."},
                "repo": _REPO,
            },
        },
    },
    {
        "name": "trace",
        "description": (
            "Follow dependencies. One symbol: what it calls/uses, two levels deep. Two symbols: the chain "
            "that connects `source` to `target`, with the line of each hop."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "source": {"type": "string", "description": "Starting symbol."},
                "target": {"type": "string", "description": "Optional symbol to reach."},
                "repo": _REPO,
            },
            "required": ["source"],
        },
    },
]

# small models often invent argument names; accept the obvious synonyms
_ALIASES = {
    "find": {"query": ("query", "q", "name", "symbol", "text", "pattern", "search", "target", "path", "term")},
    "show": {"target": ("target", "symbol", "name", "path", "file", "query", "file_path", "filepath", "location")},
    "usages": {"symbol": ("symbol", "name", "target", "query", "q")},
    "map": {"path": ("path", "dir", "directory", "file", "target", "query")},
    "trace": {"source": ("source", "from", "symbol", "name", "start", "query"),
              "target": ("target", "to", "end", "dest", "destination")},
}


def _as_bool(v) -> bool:
    if isinstance(v, str):
        return v.strip().lower() in ("1", "true", "yes", "y", "on")
    return bool(v)


def _as_int(v, default: int) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def cap(text: str, max_tokens: int = 0) -> str:
    """Hard output budget; cuts at a line boundary and says so."""
    max_tokens = max_tokens or MAX_TOKENS
    if est_tokens(text) <= max_tokens:
        return text
    limit = int(max_tokens * 3.3)
    cut = text.rfind("\n", 0, limit)
    if cut < limit * 0.5:
        cut = limit
    return text[:cut].rstrip() + "\n… output capped; narrow the query or use show with a line range."


class ToolHost:
    """Runs tools against a workspace. Shared by the MCP server and the CLI."""

    def __init__(self, workspace: Workspace):
        self.ws = workspace

    def call(self, name: str, args: dict) -> str:
        args = dict(args or {})
        if name not in _ALIASES:
            return f"unknown tool {name!r}. tools: find, show, usages, map, trace."
        for canon, names in _ALIASES[name].items():
            if args.get(canon) in (None, ""):
                for alt in names:
                    if args.get(alt) not in (None, ""):
                        args[canon] = args[alt]
                        break
        if name == "show" and args.get("target") and args.get("start_line"):
            # tolerate show(path, start_line, end_line)
            a = _as_int(args.get("start_line"), 0)
            b = _as_int(args.get("end_line"), 0)
            if a:
                args["target"] = f"{args['target']}:{a}" + (f"-{b}" if b >= a else "")
        ws = self.ws
        if not ws.indexes:
            return "no repository is connected. Start the server inside a project, or pass --repo <path>."
        if not ws.wait_ready(FIRST_BUILD_WAIT_S):
            pass    # answer from what is indexed so far; the engine adds a note
        scanned = ws.touch()
        repo = args.get("repo") or None
        if isinstance(repo, str):
            repo = repo.strip() or None

        def run():
            eng = ws.engine
            eng.missed = False
            if name == "find":
                text = eng.find(str(args.get("query") or ""), repo=repo, kind=(args.get("kind") or None),
                                limit=_as_int(args.get("limit"), 8))
            elif name == "show":
                text = eng.show(str(args.get("target") or ""), repo=repo, max_lines=_as_int(args.get("max_lines"), 80))
            elif name == "usages":
                text = eng.usages(str(args.get("symbol") or ""), repo=repo, tests=_as_bool(args.get("tests")),
                                  limit=_as_int(args.get("limit"), 12))
            elif name == "map":
                text = eng.map(str(args.get("path") or ""), repo=repo)
            else:
                text = eng.trace(str(args.get("source") or ""), str(args.get("target") or ""), repo=repo,
                                 depth=_as_int(args.get("depth"), 2))
            return text, eng.missed

        try:
            out, missed = run()
        except sqlite3.DatabaseError as e:
            # the index file was deleted or damaged under a running server: it is a cache, rebuild it
            if not any([idx.heal() for idx in ws.indexes]):
                raise
            log(f"index recreated after {type(e).__name__}: {e}")
            ws.rebuild_from_scratch(FIRST_BUILD_WAIT_S)     # same wait as a cold start
            scanned = True
            out, missed = run()
        if missed and not scanned and ws.recheck_now():
            # nothing by that name, but files were added or removed since the last scan: look again
            out, _ = run()
        if ws.missing and name == "map" and not args.get("path"):
            out += "\n" + "\n".join(f"not found: {m}" for m in ws.missing)
        return cap(out)


class StdioServer:
    def __init__(self, workspace_factory, stdin=None, stdout=None):
        self._factory = workspace_factory
        self._in = stdin or sys.stdin.buffer
        self._out = stdout or sys.stdout.buffer
        self._wlock = threading.Lock()
        self._host: ToolHost | None = None
        self._host_lock = threading.Lock()
        self._framed = False       # Content-Length framing (legacy clients)
        self._calls = 0
        self._tokens = 0
        self._tool_lock = threading.Lock()
        self._workers: list[threading.Thread] = []

    # ── transport ──────────────────────────────────────────────────
    def _send(self, msg: dict):
        data = json.dumps(msg, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        with self._wlock:
            try:
                if self._framed:
                    self._out.write(b"Content-Length: %d\r\n\r\n" % len(data) + data)
                else:
                    self._out.write(data + b"\n")
                self._out.flush()
            except (BrokenPipeError, OSError, ValueError):
                raise SystemExit(0)

    def _read(self):
        """One JSON-RPC message (dict or list), or None at end of input."""
        while True:
            line = self._in.readline()
            if not line:
                return None
            stripped = line.strip()
            if not stripped:
                continue
            if stripped.lower().startswith(b"content-length:"):
                self._framed = True
                try:
                    length = int(stripped.split(b":", 1)[1])
                except ValueError:
                    continue
                while True:               # remaining headers
                    h = self._in.readline()
                    if not h or not h.strip():
                        break
                body = self._in.read(length)
                if not body:
                    return None
                stripped = body
            try:
                return json.loads(stripped.decode("utf-8", errors="replace"))
            except ValueError:
                self._send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}})

    # ── workspace (lazy, never fatal) ──────────────────────────────
    def host(self) -> ToolHost:
        with self._host_lock:
            if self._host is None:
                ws = self._factory()
                ws.build_async()
                self._host = ToolHost(ws)
            return self._host

    def _warm(self):
        try:
            self.host()
        except Exception as e:
            log(f"workspace start failed: {type(e).__name__}: {e}")

    # ── dispatch ───────────────────────────────────────────────────
    def handle(self, msg: dict):
        if not isinstance(msg, dict):
            return None
        mid = msg.get("id")
        method = msg.get("method")
        if method is None:
            return None                       # a response to us; nothing to do
        is_request = "id" in msg
        params = msg.get("params") or {}

        def ok(result):
            return {"jsonrpc": "2.0", "id": mid, "result": result} if is_request else None

        if method == "initialize":
            asked = params.get("protocolVersion")
            version = asked if asked in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0]
            threading.Thread(target=self._warm, name="intelligraph-warm", daemon=True).start()
            return ok({
                "protocolVersion": version,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "intelligraph", "version": __version__},
                "instructions": INSTRUCTIONS,
            })
        if method == "ping":
            return ok({})
        if method == "tools/list":
            return ok({"tools": TOOLS})
        if method == "tools/call":
            # run off the read loop so pings and cancellations stay responsive
            # while a first-time index build is being waited on
            t = threading.Thread(target=self._run_tool, args=(mid, is_request, params),
                                 name="intelligraph-tool", daemon=True)
            self._workers = [w for w in self._workers if w.is_alive()] + [t]
            t.start()
            return None
        if method in ("resources/list", "resources/templates/list", "prompts/list"):
            key = {"resources/list": "resources", "resources/templates/list": "resourceTemplates",
                   "prompts/list": "prompts"}[method]
            return ok({key: []})
        if method == "logging/setLevel":
            return ok({})
        if method.startswith("notifications/") or not is_request:
            return None
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"method not found: {method}"}}

    def _run_tool(self, mid, is_request: bool, params: dict):
        name = params.get("name") or ""
        args = params.get("arguments") or {}
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except ValueError:
                args = {"query": args}
        t0 = time.time()
        is_error = False
        try:
            host = self.host()
            with self._tool_lock:
                text = host.call(name, args if isinstance(args, dict) else {})
        except Exception as e:
            is_error = True
            text = f"{name} failed: {type(e).__name__}: {e}. The index is still usable; try a simpler query."
            log(f"tool {name} raised: {traceback.format_exc()}")
        self._calls += 1
        self._tokens += est_tokens(text)
        log(f"call {name} {json.dumps(args, ensure_ascii=False)[:200]} -> {est_tokens(text)} tok"
            f" in {1000 * (time.time() - t0):.0f} ms")
        if is_request:
            try:
                self._send({"jsonrpc": "2.0", "id": mid,
                            "result": {"content": [{"type": "text", "text": text}], "isError": is_error}})
            except SystemExit:
                pass

    def serve(self):
        log(f"server {__version__} started (pid {os.getpid()}, cwd {os.getcwd()})")
        while True:
            try:
                msg = self._read()
            except SystemExit:
                break
            except Exception as e:
                log(f"read error: {type(e).__name__}: {e}")
                break
            if msg is None:
                break
            batch = msg if isinstance(msg, list) else [msg]
            replies = []
            for m in batch:
                try:
                    r = self.handle(m)
                except Exception as e:      # last line of defence: never die on one message
                    log(f"handler error: {traceback.format_exc()}")
                    r = None
                    if isinstance(m, dict) and "id" in m:
                        r = {"jsonrpc": "2.0", "id": m.get("id"),
                             "error": {"code": -32603, "message": f"internal error: {type(e).__name__}"}}
                if r is not None:
                    replies.append(r)
            try:
                if isinstance(msg, list):
                    if replies:
                        self._send(replies)
                else:
                    for r in replies:
                        self._send(r)
            except SystemExit:
                break
        for w in self._workers:               # let in-flight calls answer before exiting
            w.join(timeout=FIRST_BUILD_WAIT_S + 10)
        log(f"server stopped after {self._calls} calls, ~{self._tokens} tokens returned")


def serve(cwd: str | None = None, repos: list[str] | None = None):
    """Entry point used by `intelligraph serve` / `python -m intelligraph serve`."""
    out = sys.stdout.buffer
    # anything that prints by accident must not corrupt the protocol stream
    sys.stdout = sys.stderr
    StdioServer(lambda: Workspace(cwd=cwd, extra_repos=repos), stdin=sys.stdin.buffer, stdout=out).serve()
