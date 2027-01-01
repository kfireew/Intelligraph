"""Command line: `intelligraph <command>` or `python -m intelligraph <command>`.

  serve                 MCP server on stdio (what opencode / Claude Code launch)
  index [--full]        build or refresh the index, print what was found
  find|show|usages|map|trace ...   the same tools the agent gets
  status                repositories, index state, layers
  graphs [--check]      build the optional code-review-graph / graphify graphs, if the tools are installed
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


def cmd_graphs(args):
    """Build the optional graphs with whatever tools this machine has, then merge them into the index."""
    import os
    from . import graphs
    ws = _workspace(args)
    repos = [i for i in ws.indexes if os.path.isdir(i.root)]         # a downloaded snapshot has no checkout
    if not repos:
        _print("no repository with a checkout here (snapshots carry the graphs they were built with)")
        return 0
    only = tuple(k for k in (args.only or "").replace("code-review-graph", "crg").split(",") if k)
    unknown = [k for k in only if k not in graphs.BUILDERS]
    if unknown:
        _print(f"unknown graph: {', '.join(unknown)} (choose from: crg, graphify)")
        return 2
    width = max(len(b["title"]) for b in graphs.BUILDERS.values())
    problems = 0
    any_installed = False
    for idx in repos:
        _print(f"{idx.name}  ({idx.root})")
        if args.check:
            for c in graphs.check(idx.root):
                any_installed = any_installed or c["installed"]
                tool = (f"installed{' ' + c['version'] if c['version'] else ''} ({c['how']})" if c["installed"]
                        else "not installed")
                graph = f"graph is there, {c['age']}" if c["graph"] else "no graph yet"
                _print(f"  {c['title']:<{width}}  {tool} · {graph}")
            _print(f"  index layers now: {idx.meta('layers') or 'not indexed yet'}")
            continue
        for r in graphs.build(idx.root, only=only, if_missing=args.if_missing, timeout=args.timeout):
            any_installed = any_installed or r["status"] != "not installed"
            problems += r["status"] not in ("built", "kept")
            took = f" in {r['seconds']} s" if r["status"] == "built" else ""
            _print(f"  {r['title']:<{width}}  {r['status']}{took}" + (f" - {r['detail']}" if r["detail"] else ""))
        st = ws._build_one(idx)
        if st.get("error"):
            _print(f"  index: ERROR {st['error']}")
            problems += 1
            continue
        from . import sources
        _print(f"  index: layers {st.get('layers', 'scan')}")
        for line in sources.report(idx):
            _print(f"    + {line}")
    if not any_installed:
        _print("Neither tool is installed here. That is fine: the index reads TypeScript, JavaScript and Python"
               " by itself.\nInstall them only for what they add - code-review-graph: "
               + graphs.BUILDERS["crg"]["adds"] + "; graphify: " + graphs.BUILDERS["graphify"]["adds"] + ".")
    return 1 if (args.strict and problems) else 0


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

  `intelligraph init --opencode` writes this for you, together with a `lean` agent
  (short instructions, few tools) for models with a small context window.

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
    if args.opencode or args.lean_default:
        from .clients import write_opencode
        try:
            oc = write_opencode(root, cmd, default=args.lean_default)
        except (OSError, ValueError) as e:
            _print(f"could not update opencode.json: {e}")
            return 1
        _print(f"updated {oc}: added the intelligraph MCP server and the `lean` agent"
               + (" (now the default agent)" if args.lean_default else ""))
        if not args.lean_default:
            _print("pick the agent with Tab in opencode, or `opencode --agent lean`; "
                   "`intelligraph init --lean-default` makes it the default")
        return 0
    _print(CLIENT_SNIPPET.format(cmd_json=json.dumps(cmd), cmd_plain=quoted))
    return 0


def cmd_docs(args):
    from .docs import generate, stale_modules
    ws = _workspace(args)
    ws.build()
    from .chat import LLM, context_tokens
    ctx = args.context or context_tokens()
    llm = None
    if args.write:
        llm = LLM.from_env(url=args.url, model=args.model)
        if llm is None:
            _print("--write needs a model: set INTELLIGRAPH_LLM_URL and INTELLIGRAPH_LLM_MODEL (or pass --url/--model)")
            return 2
    code = 0
    for idx in ws.indexes if args.all else ws.indexes[:1]:
        out_dir = args.out or os.path.join(idx.root, "docs", "intelligraph")
        if args.check:
            st = stale_modules(idx, out_dir, args.max_modules, ctx)
            if st["stale"] or st["missing"]:
                code = 1
            _print(f"{idx.name}: {len(st['stale'])} module descriptions out of date, {len(st['missing'])} never written")
            for d in st["stale"]:
                _print(f"  changed: {d or '.'}")
            for d in st["missing"][:40]:
                _print(f"  missing: {d or '.'}")
            continue

        def progress(done, total, label, name=idx.name):
            if llm is not None:
                print(f"  [{done + 1}/{total}] {label}", file=sys.stderr, flush=True)

        files = generate(idx, out_dir, llm=llm, max_modules=args.max_modules, context_tokens=ctx,
                         api=not args.no_api, progress=progress, force=args.force)
        rep = files.report
        _print(f"{idx.name}: wrote {len(files)} files to {out_dir}")
        if llm is not None:
            _print(f"  model {rep['model']}: {rep['model_calls']} calls, {len(rep['written'])} modules written, "
                   f"{len(rep['reused'])} unchanged and reused, {rep['dropped_statements']} unsupported statements removed")
        elif rep["stale"]:
            _print(f"  {len(rep['stale'])} module descriptions are older than the code (run again with --write)")
        for f in rep["failed"]:
            _print(f"  failed: {f}")
            code = 1
    return code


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
    from .sync import refresh_all, sync_from_pod
    ws = _workspace(args)
    token = args.token or os.environ.get("INTELLIGRAPH_TOKEN", "")
    if not args.pod and not args.project:
        # no arguments: refresh every snapshot downloaded earlier
        results = refresh_all(ws.primary_root, token=token, insecure=args.insecure)
        if not results:
            _print("nothing to refresh: no snapshot here remembers its pod.\n"
                   "First time: intelligraph sync --pod https://your-pod --project <id>")
            return 1
        for r in results:
            if r.get("error"):
                _print(f"{r['project']}: failed - {r['error']}")
            else:
                _print(f"{r['project']}: refreshed" + (f" ({r['revision']})" if r.get("revision") else ""))
        return 1 if any(r.get("error") for r in results) else 0
    if not args.pod or not args.project:
        _print("sync needs both --pod and --project (or neither, to refresh what was downloaded before)")
        return 2
    try:
        info = sync_from_pod(ws.primary_root, args.pod, args.project, token=token,
                             name=args.name or "", insecure=args.insecure,
                             layers_for=ws.indexes[0] if args.layers and ws.indexes else None)
    except (RuntimeError, ValueError) as e:
        _print(f"sync failed: {e}")
        return 1
    if info.get("snapshot"):
        _print(f"snapshot of {info['project']}" + (f" ({info['revision']})" if info.get("revision") else "")
               + f" saved to {info['snapshot']}")
        _print(f"listed in {info.get('registered_in')} - the tools now also answer for it")
        _print("to bring it up to date later, run: intelligraph sync")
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

    p = sub.add_parser("graphs", parents=[common],
                       help="build the optional code-review-graph / graphify graphs with the tools this"
                            " machine has, and merge them into the index")
    p.add_argument("--check", action="store_true", help="only report which tools and graphs are there; run nothing")
    p.add_argument("--if-missing", action="store_true", help="leave a graph that already exists alone")
    p.add_argument("--only", help="crg, graphify, or both separated by a comma (default: both)")
    p.add_argument("--timeout", type=int, default=900, help="seconds each tool may run (default 900)")
    p.add_argument("--strict", action="store_true", help="exit 1 if a graph could not be built (default: exit 0)")
    p.set_defaults(fn=cmd_graphs)
    sub.add_parser("status", parents=[common], help="show repositories and index state").set_defaults(fn=cmd_status)
    p = sub.add_parser("init", parents=[common], help="write .intelligraph.json, set up the coding agent")
    p.add_argument("--opencode", action="store_true",
                   help="add the MCP server and a `lean` agent (short prompt, few tools) to opencode.json")
    p.add_argument("--lean-default", action="store_true",
                   help="like --opencode, and make `lean` the default agent")
    p.set_defaults(fn=cmd_init)
    p = sub.add_parser("docs", parents=[common], help="generate Markdown documentation")
    p.add_argument("--out"); p.add_argument("--all", action="store_true", help="every connected repository")
    p.add_argument("--write", "--llm", dest="write", action="store_true",
                   help="let the model write the descriptions of modules whose code changed"
                        " (needs INTELLIGRAPH_LLM_URL and INTELLIGRAPH_LLM_MODEL)")
    p.add_argument("--check", action="store_true",
                   help="only report which descriptions are out of date; exit 1 if any (for CI)")
    p.add_argument("--force", action="store_true", help="rewrite every description, changed or not")
    p.add_argument("--no-api", action="store_true", help="skip the one-line descriptions of undocumented exports")
    p.add_argument("--context", type=int, default=0,
                   help="the model's context window in tokens (default: INTELLIGRAPH_CONTEXT or 8192)")
    p.add_argument("--max-modules", type=int, default=80)
    p.add_argument("--url"); p.add_argument("--model")
    p.set_defaults(fn=cmd_docs)
    p = sub.add_parser("ask", parents=[common], help="answer a question about the code")
    p.add_argument("question", nargs="+"); p.add_argument("--url"); p.add_argument("--model")
    p.add_argument("--evidence", action="store_true", help="print the evidence pack instead of calling a model")
    p.set_defaults(fn=cmd_ask)
    p = sub.add_parser("sync", parents=[common],
                       help="download a project's snapshot from a pod, or refresh the ones downloaded before")
    p.add_argument("--pod", help="pod base URL (omit both --pod and --project to refresh earlier downloads)")
    p.add_argument("--project", help="project id on the pod")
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
