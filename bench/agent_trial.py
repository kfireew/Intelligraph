#!/usr/bin/env python3
"""Run the same code questions through opencode with and without the intelligraph tools.

This measures the thing that matters in daily use: does YOUR model, inside opencode, get
the right answer, and how much of its context does it spend getting there?

    python bench/agent_trial.py --repo /path/to/checkout --tasks bench/tasks/excalidraw.json \\
        --url http://your-llm-host/v1 --model your-model-name --context 16384

Each task runs once per arm:
  plain         opencode with its built-in tools only (grep, read, glob, bash ...)
  intelligraph  the same, plus the intelligraph MCP server
  lean          the intelligraph MCP server with the short "lean" agent that
                `intelligraph init --opencode` writes (add it with --arms plain,intelligraph,lean)

Answers are scored automatically against the expected files/strings in the task file.
Nothing is written to the repository under test (edits are denied in the config used).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
PATH_RE = re.compile(r"[\w@.\-/\\]+\.(?:tsx?|jsx?|mjs|cjs|py|md|json|java|go|rs|vue|svelte)\b")


def est_tokens(text: str) -> int:
    return (len(text) + 3) // 4


def config(args, arm: str) -> dict:
    cfg = {
        "$schema": "https://opencode.ai/config.json",
        "autoupdate": False,
        "share": "disabled",
        "provider": {"trial": {
            "npm": "@ai-sdk/openai-compatible",
            "name": "trial",
            "options": {"baseURL": args.url, "apiKey": args.api_key or "none", "timeout": args.timeout * 1000},
            "models": {args.model: {"name": args.model,
                                    "limit": {"context": args.context, "output": args.max_output}}},
        }},
        "model": f"trial/{args.model}",
        "permission": {"edit": "deny", "webfetch": "deny"},
        "agent": {"title": {"disable": True}},
    }
    serve = [sys.executable, os.path.join(ROOT, "run.py"), "serve"]
    if arm == "intelligraph":
        cfg["mcp"] = {"intelligraph": {"type": "local", "enabled": True, "command": serve}}
    elif arm == "lean":             # exactly what `intelligraph init --lean-default` writes
        sys.path.insert(0, ROOT)
        from intelligraph.clients import opencode_settings
        lean = opencode_settings(serve, default=True)
        cfg["mcp"] = lean["mcp"]
        cfg["agent"].update(lean["agent"])
        cfg["agent"]["lean"]["permission"]["edit"] = "deny"
        cfg["default_agent"] = lean["default_agent"]
    return cfg


def run_one(args, task: dict, arm: str, out_dir: str) -> dict:
    env = dict(os.environ)
    env.update({
        "OPENCODE_CONFIG_CONTENT": json.dumps(config(args, arm)),
        "OPENCODE_DISABLE_MODELS_FETCH": "1", "OPENCODE_DISABLE_AUTOUPDATE": "1",
        "OPENCODE_DISABLE_LSP_DOWNLOAD": "1",
    })
    if args.home:
        env["HOME"] = args.home
    base = os.path.join(out_dir, f"{task['id']}.{arm}")
    cmd = [args.opencode, "run", "--print-logs", "--format", "json", "--dir", args.repo, task["prompt"]]
    t0 = time.time()
    status = "ok"
    with open(base + ".events.jsonl", "wb") as out, open(base + ".log", "wb") as err:
        try:
            p = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=out, stderr=err, env=env,
                               cwd=args.repo, timeout=args.timeout)
            if p.returncode != 0:
                status = f"exit {p.returncode}"
        except subprocess.TimeoutExpired:
            status = "timeout"
    seconds = round(time.time() - t0, 1)

    tools, texts, steps = [], [], []
    final_text = ""
    with open(base + ".events.jsonl", encoding="utf-8", errors="replace") as f:
        for ln in f:
            try:
                e = json.loads(ln)
            except ValueError:
                continue
            part = e.get("part") or {}
            if e.get("type") == "tool_use":
                st = part.get("state") or {}
                tools.append({"tool": part.get("tool"), "input": st.get("input"),
                              "status": st.get("status"),
                              "output_tokens": est_tokens(str(st.get("output") or st.get("error") or ""))})
                final_text = ""
            elif e.get("type") == "text":
                texts.append(part.get("text") or "")
                final_text += (part.get("text") or "") + "\n"
            elif e.get("type") == "step_finish":
                steps.append(part.get("tokens") or {})
            elif e.get("type") == "error":
                status = "error: " + json.dumps(e.get("error") or e)[:200]
    answer = final_text.strip() or (texts[-1] if texts else "")
    score = check(task, answer, args.repo)
    peak = max((s.get("total") or 0 for s in steps), default=0)
    return {
        "task": task["id"], "arm": arm, "status": status, "seconds": seconds, **score,
        "steps": len(steps), "tool_calls": len(tools),
        "tools_used": [t["tool"] for t in tools],
        "failed_tool_calls": sum(1 for t in tools if t["status"] != "completed"),
        "tool_output_tokens": sum(t["output_tokens"] for t in tools),
        "peak_context_tokens": peak,
        "context_left": (args.context - peak) if peak else None,
        "generated_tokens": sum((s.get("output") or 0) + (s.get("reasoning") or 0) for s in steps),
        "answer": answer[:1500],
    }


def _norm(p: str, repo: str) -> str:
    p = p.replace("\\", "/").strip("`'\"*.,:;()[]")
    repo = os.path.abspath(repo).replace("\\", "/").rstrip("/") + "/"
    if p.startswith(repo):
        p = p[len(repo):]
    return p.lstrip("./")


def check(task: dict, answer: str, repo: str) -> dict:
    """correct = everything expected is there and nothing wrong was added."""
    low = answer.lower()
    out: dict = {}
    ok = bool(answer)
    for group in task.get("must_contain", []):
        alts = group if isinstance(group, list) else [group]
        if not any(a.lower() in low for a in alts):
            ok = False
            out.setdefault("missing", []).append(alts[0])
    for bad in task.get("must_not_contain", []):
        if bad.lower() in low:
            ok = False
            out.setdefault("wrong", []).append(bad)
    if "files" in task:
        want = set(task["files"])
        ignore = set(task.get("ignore_files", []))
        said = set()
        for m in PATH_RE.finditer(answer):
            p = _norm(m.group(0), repo)
            # accept a shortened path when it names exactly one expected file
            full = [w for w in want | ignore if w == p or w.endswith("/" + p)]
            said.add(full[0] if len(full) == 1 else p)
        found = want & said
        wrong = sorted(p for p in said - want - ignore
                       if not re.search(r"(^|/)(tests?|__tests__)/|\.(test|spec)\.", p) or task.get("tests_are_wrong"))
        out.update(found=len(found), expected=len(want), wrong_files=wrong,
                   missing_files=sorted(want - said))
        if found != want or wrong:
            ok = False
    out["correct"] = ok
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--repo", required=True, help="checkout to ask questions about")
    ap.add_argument("--tasks", required=True, help="JSON file with the tasks")
    ap.add_argument("--url", required=True, help="OpenAI-compatible base URL, e.g. http://host:8000/v1")
    ap.add_argument("--model", required=True)
    ap.add_argument("--api-key", default=os.environ.get("TRIAL_API_KEY", ""))
    ap.add_argument("--context", type=int, default=16384, help="the model's context window in tokens")
    ap.add_argument("--max-output", type=int, default=1536)
    ap.add_argument("--arms", default="plain,intelligraph")
    ap.add_argument("--only", default="", help="comma-separated task ids")
    ap.add_argument("--timeout", type=int, default=1200, help="seconds per run")
    ap.add_argument("--opencode", default=shutil.which("opencode") or "opencode")
    ap.add_argument("--home", default="", help="use a separate HOME so your own opencode config is not read")
    ap.add_argument("--out", default="", help="directory for logs and results (default: a temp dir)")
    args = ap.parse_args(argv)
    args.repo = os.path.abspath(args.repo)

    with open(args.tasks, encoding="utf-8") as f:
        tasks = json.load(f)["tasks"]
    if args.only:
        keep = set(args.only.split(","))
        tasks = [t for t in tasks if t["id"] in keep]
    out_dir = args.out or tempfile.mkdtemp(prefix="agent-trial-")
    os.makedirs(out_dir, exist_ok=True)
    arms = [a for a in args.arms.split(",") if a]
    if "intelligraph" in arms or "lean" in arms:      # build the index up front so the first question does not pay for it
        subprocess.run([sys.executable, os.path.join(ROOT, "run.py"), "index", "--cwd", args.repo],
                       stdout=subprocess.DEVNULL)

    results = []
    res_path = os.path.join(out_dir, "results.jsonl")
    done = {}
    if os.path.isfile(res_path):            # an interrupted trial continues where it stopped
        with open(res_path, encoding="utf-8") as f:
            for ln in f:
                r = json.loads(ln)
                done[(r["task"], r["arm"])] = r
    # one arm at a time: the prompt prefix stays the same, so servers that cache it answer much faster
    for arm in arms:
        for task in tasks:
            if (task["id"], arm) in done:
                results.append(done[(task["id"], arm)])
                continue
            r = run_one(args, task, arm, out_dir)
            results.append(r)
            with open(res_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(r) + "\n")
            print(f"{task['id']:<22} {arm:<13} {'RIGHT' if r['correct'] else 'WRONG':<6} {r['status']:<8} "
                  f"{r['seconds']:>6}s  steps {r['steps']:<2} tool-output {r['tool_output_tokens']:>6} tok  "
                  f"peak context {r['peak_context_tokens']}", flush=True)
    print()
    print(summary(results, arms, args))
    print(f"\nlogs and answers: {out_dir}")
    return 0


def summary(results: list[dict], arms: list[str], args) -> str:
    lines = [f"model {args.model}, context {args.context} tokens, {len({r['task'] for r in results})} tasks", "",
             "| arm | right | timed out / failed | steps | tool output read (tok) | peak context (tok) | seconds |",
             "|---|---:|---:|---:|---:|---:|---:|"]
    for arm in arms:
        rs = [r for r in results if r["arm"] == arm]
        if not rs:
            continue
        n = len(rs)
        avg = lambda k: round(sum(r[k] or 0 for r in rs) / n)      # noqa: E731
        lines.append(f"| {arm} | {sum(r['correct'] for r in rs)}/{n} | {sum(r['status'] != 'ok' for r in rs)} | "
                     f"{avg('steps')} | {avg('tool_output_tokens')} | {avg('peak_context_tokens')} | {avg('seconds')} |")
    return "\n".join(lines)


if __name__ == "__main__":
    sys.exit(main())
