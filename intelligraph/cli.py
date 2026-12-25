"""Command line: `intelligraph <command>` or `python -m intelligraph <command>`.

  serve                 MCP server on stdio (what opencode / Claude Code launch)
  index [--full]        build or refresh the index, print what was found
  find|show|usages|map|trace ...   the same tools the agent gets
  status                repositories, index state, layers
  init                  write .intelligraph.json and print the client config
  docs [--out DIR]      generate Markdown documentation from the index
  ask "question"        answer a question with an OpenAI-compatible model
  sync --pod URL --project ID      download a repository snapshot built by a pod
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time

from . import __version__


def _workspace(args):
    from .workspace import Workspace
    return Workspace(cwd=getattr(args, "cwd", None), extra_repos=getattr(args, "repo", None) or [])


def _print(text: str):
    try:
        sys.stdout.write(text + "\n")
    except UnicodeEncodeError:
        sys.stdout.buffer.write((text + "\n").encode("utf-8", "replace"))


def cmd_serve(args):
    from .server import serve
    serve(cwd=args.cwd, repos=args.repo or [])
    return 0


def cmd_index(args):
    ws = _workspace(args)
    for st in ws.build(full=args.full):
        if st.get("error"):
            _print(f"{st['repo']}: ERROR {st['error']}")
            continue
        _print(f"{st['repo']}: {st['files']} files, {st['symbols']} symbols, {st['refs']} references"
               f" ({st['scanned']} scanned, {st['seconds']}s; layers: {st.get('layers', 'scan')})")
    for m in ws.missing:
        _print(f"missing: {m}")
    return 0


def cmd_tool(args):
    from .server import ToolHost
    from .textutil import est_tokens
    ws = _workspace(args)
    ws.build()
    host = ToolHost(ws)
    params = {"repo": getattr(args, "in_repo", None)}
    if args.command == "find":
        params.update(query=" ".join(args.query), kind=args.kind)
    elif args.command == "show":
        params.update(target=args.target, max_lines=args.max_lines)
    elif args.command == "usages":
        params.update(symbol=args.symbol, tests=args.tests)
    elif args.command == "map":
        params.update(path=args.path or "")
    elif args.command == "trace":
        params.update(source=args.source, target=args.target or "")
    out = host.call(args.command, params)
    _print(out)
    if args.tokens:
        print(f"[~{est_tokens(out)} tokens]", file=sys.stderr)
    return 0


def cmd_status(args):
    ws = _workspace(args)
    ws.build()
    from .workspace import home_dir
    _print(f"intelligraph {__version__} · python {sys.version.split()[0]} · index home {home_dir()}")
    _print(ws.status())
    return 0


CLIENT_SNIPPET = """\
opencode  (opencode.json in the project, or ~/.config/opencode/opencode.json):
  {{
    "mcp": {{
      "intelligraph": {{
        "type": "local",
        "command": {cmd_json},
        "enabled": true
      }}
    }}
  }}

Claude Code:
  claude mcp add intelligraph -- {cmd_plain}

Optional, for AGENTS.md / CLAUDE.md (the server already tells the agent this):
  Use the intelligraph tools before grep or reading whole files: find -> show -> usages.
  Run usages before changing or removing a symbol.
"""


def serve_command() -> list[str]:
    """The command an MCP client should launch, valid from any working directory."""
    py = sys.executable.replace("\\", "/")
    pkg_parent = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    launcher = os.path.join(pkg_parent, "run.py")
    if os.path.isfile(launcher):            # unzipped download or a source checkout
        return [py, launcher.replace("\\", "/"), "serve"]
    return [py, "-m", "intelligraph", "serve"]   # installed with pip


def cmd_init(args):
    from .workspace import CONFIG_NAME, find_project_root
    root = find_project_root(args.cwd or os.getcwd())
    path = os.path.join(root, CONFIG_NAME)
    cfg = {}
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8-sig") as f:
                cfg = json.load(f)
        except (OSError, ValueError):
            cfg = {}
    repos = list(cfg.get("repos") or [])
    for r in args.repo or []:
        if r not in repos:
            repos.append(r)
    cfg["repos"] = repos
    with open(path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)
        f.write("\n")
    _print(f"wrote {path} ({len(repos)} extra repositor{'y' if len(repos) == 1 else 'ies'})")
    ws = _workspace(args)
    for st in ws.build():
        if st.get("error"):
            _print(f"{st['repo']}: ERROR {st['error']}")
        else:
            _print(f"{st['repo']}: indexed {st['files']} files, {st['symbols']} symbols in {st['seconds']}s"
                   f" (layers: {st.get('layers', 'scan')})")
    for m in ws.missing:
        _print(f"missing: {m}")
    cmd = serve_command()
    quoted = " ".join(f'"{c}"' if " " in c else c for c in cmd)
    _print("")
    _print(CLIENT_SNIPPET.format(cmd_json=json.dumps(cmd), cmd_plain=quoted))
    return 0


def cmd_docs(args):
    from .docs import generate
    ws = _workspace(args)
    ws.build()
    llm = None
    if args.llm:
        from .chat import LLM
        llm = LLM.from_env()
    for idx in ws.indexes if args.all else ws.indexes[:1]:
        out_dir = args.out or os.path.join(idx.root, "docs", "intelligraph")
        files = generate(idx, out_dir, llm=llm)
        _print(f"{idx.name}: wrote {len(files)} files to {out_dir}")
    return 0


def cmd_ask(args):
    from .chat import LLM, answer
    ws = _workspace(args)
    ws.build()
    llm = LLM.from_env(url=args.url, model=args.model)
    if args.evidence or llm is None:
        from .chat import build_evidence
        ev = build_evidence(ws.engine, " ".join(args.question))
        _print(ev.text)
        if llm is None and not args.evidence:
            print("\n(no model configured: set INTELLIGRAPH_LLM_URL and INTELLIGRAPH_LLM_MODEL to get an answer;"
                  " the evidence above is what the model would have been given)", file=sys.stderr)
        return 0
    res = answer(ws.engine, " ".join(args.question), llm)
    _print(res["answer"])
    print(f"[evidence ~{res['evidence_tokens']} tokens; {res['seconds']:.1f}s]", file=sys.stderr)
    return 0


def cmd_sync(args):
    from .sync import sync_from_pod
    ws = _workspace(args)
    try:
        info = sync_from_pod(ws.primary_root, args.pod, args.project,
                             token=args.token or os.environ.get("INTELLIGRAPH_TOKEN", ""),
                             name=args.name or "", insecure=args.insecure,
                             layers_for=ws.indexes[0] if args.layers and ws.indexes else None)
    except (RuntimeError, ValueError) as e:
        _print(f"sync failed: {e}")
        return 1
    if info.get("snapshot"):
        _print(f"snapshot of {info['project']} saved to {info['snapshot']}")
        _print(f"listed in {info.get('registered_in')} - the tools now also answer for it")
    if info.get("note"):
        _print(info["note"])
    if args.layers:
        for st in _workspace(args).build():
            _print(f"{st['repo']}: layers {st.get('layers', 'scan')}")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="intelligraph", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--version", action="version", version=__version__)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--cwd", help="project directory (default: current directory)")
    common.add_argument("--repo", action="append", help="extra repository to connect (repeatable)")
    sub = ap.add_subparsers(dest="command")

    sub.add_parser("serve", parents=[common], help="run the MCP server on stdio").set_defaults(fn=cmd_serve)
    p = sub.add_parser("index", parents=[common], help="build or refresh the index")
    p.add_argument("--full", action="store_true", help="rebuild from scratch")
    p.set_defaults(fn=cmd_index)

    tool_common = argparse.ArgumentParser(add_help=False)
    tool_common.add_argument("--in", dest="in_repo", help="limit to one repository by name")
    tool_common.add_argument("--tokens", action="store_true", help="print the token estimate to stderr")
    p = sub.add_parser("find", parents=[common, tool_common]); p.add_argument("query", nargs="+")
    p.add_argument("--kind"); p.set_defaults(fn=cmd_tool)
    p = sub.add_parser("show", parents=[common, tool_common]); p.add_argument("target")
    p.add_argument("--max-lines", type=int, default=80); p.set_defaults(fn=cmd_tool)
    p = sub.add_parser("usages", parents=[common, tool_common]); p.add_argument("symbol")
    p.add_argument("--tests", action="store_true"); p.set_defaults(fn=cmd_tool)
    p = sub.add_parser("map", parents=[common, tool_common]); p.add_argument("path", nargs="?")
    p.set_defaults(fn=cmd_tool)
    p = sub.add_parser("trace", parents=[common, tool_common]); p.add_argument("source")
    p.add_argument("target", nargs="?"); p.set_defaults(fn=cmd_tool)

    sub.add_parser("status", parents=[common], help="show repositories and index state").set_defaults(fn=cmd_status)
    sub.add_parser("init", parents=[common], help="write .intelligraph.json, print client config").set_defaults(fn=cmd_init)
    p = sub.add_parser("docs", parents=[common], help="generate Markdown documentation")
    p.add_argument("--out"); p.add_argument("--all", action="store_true", help="every connected repository")
    p.add_argument("--llm", action="store_true", help="add model-written summaries (needs INTELLIGRAPH_LLM_URL)")
    p.set_defaults(fn=cmd_docs)
    p = sub.add_parser("ask", parents=[common], help="answer a question about the code")
    p.add_argument("question", nargs="+"); p.add_argument("--url"); p.add_argument("--model")
    p.add_argument("--evidence", action="store_true", help="print the evidence pack instead of calling a model")
    p.set_defaults(fn=cmd_ask)
    p = sub.add_parser("sync", parents=[common], help="download graph layers from a pod")
    p.add_argument("--pod", required=True, help="pod base URL")
    p.add_argument("--project", required=True, help="project id on the pod")
    p.add_argument("--token", help="MCP token of the project (or INTELLIGRAPH_TOKEN)")
    p.add_argument("--name", help="name to give the repository locally")
    p.add_argument("--layers", action="store_true",
                   help="also attach the pod's graph.db / graph.json to the local index of this repository")
    p.add_argument("--insecure", action="store_true", help="skip TLS verification (self-signed pod)")
    p.set_defaults(fn=cmd_sync)

    args = ap.parse_args(argv)
    if not getattr(args, "fn", None):
        ap.print_help()
        return 1
    try:
        return args.fn(args) or 0
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
