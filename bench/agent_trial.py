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

Programming tasks (a task with a "check" entry, see bench/tasks/bitwarden-edits.json) need --edits:
the model may then change files, the checkout is put back with `git checkout` and `git clean` before
every run, and what is scored is the change itself, not what the model says about it. Use a throwaway
checkout (`git worktree add`), never one with work in it.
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
        "permission": {"edit": "allow" if args.edits else "deny", "webfetch": "deny"},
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
        if not args.edits:
            cfg["agent"]["lean"]["permission"]["edit"] = "deny"
        cfg["default_agent"] = lean["default_agent"]
    return cfg


def git(repo: str, *argv: str) -> str:
    return subprocess.run(["git", *argv], cwd=repo, capture_output=True, text=True, errors="replace").stdout


def reset(repo: str) -> None:
    git(repo, "checkout", "-q", "--", ".")
    git(repo, "clean", "-fdq")


def check_change(task: dict, repo: str) -> dict:
    """Score the change the model made. `check` in the task:
      gone   words that must no longer occur anywhere in the tracked files
      has    {path: [text, ...]} - each text must be in that file ("re:..." is a regular expression)
      only   the files that may differ; anything else changed is a mistake"""
    spec = task["check"]
    changed = sorted(set(git(repo, "diff", "--name-only").split()) |
                     set(git(repo, "ls-files", "--others", "--exclude-standard").split()))
    problems = []
    for word in spec.get("gone", []):
        left = git(repo, "grep", "-lw", word).split()
        if left:
            problems.append(f"{word} is still in {len(left)} file(s): {', '.join(left[:3])}")
    for path, texts in spec.get("has", {}).items():
        try:
            with open(os.path.join(repo, path), encoding="utf-8", errors="replace") as f:
                body = f.read()
        except OSError:
            problems.append(f"{path} is missing")
            continue
        for text in texts:
            found = re.search(text[3:], body, re.S) if text.startswith("re:") else text in body
            if not found:
                problems.append(f"{path} lacks {text}")
    if "only" in spec:
        extra = [p for p in changed if p not in spec["only"]]
        if extra:
            problems.append("changed files it should not have: " + ", ".join(extra[:4]))
    if not changed:
        problems.append("nothing was changed")
    return {"correct": not problems, "problems": problems, "changed_files": changed}


def run_one(args, task: dict, arm: str, out_dir: str) -> dict:
    if "check" in task:
        reset(args.repo)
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
    if "check" in task:
        score = check_change(task, args.repo)
        with open(base + ".diff", "w", encoding="utf-8") as f:
            f.write(git(args.repo, "diff"))
        reset(args.repo)
    else:
        score = check(task, answer, args.repo)
    peak = max((s.get("total") or 0 for s in steps), default=0)
    return {
        "task": task["id"], "arm": arm, "status": status, "seconds": seconds, **score,
        "steps": len(steps), "tool_calls": len(tools),
        # everything the model was sent over the whole run: what a server bills, and what a slow one spends its time on
        "tokens_read": sum((s.get("input") or 0) + ((s.get("cache") or {}).get("read") or 0) for s in steps),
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
    ap.add_argument("--edits", action="store_true",
                    help="programming tasks: the model may change files, and the checkout is reset with git before every run")
    args = ap.parse_args(argv)
    args.repo = os.path.abspath(args.repo)

    with open(args.tasks, encoding="utf-8") as f:
        tasks = json.load(f)["tasks"]
    if any("check" in t for t in tasks):
        if not args.edits:
            ap.error("these tasks change files: pass --edits, and use a throwaway checkout")
        if git(args.repo, "status", "--porcelain").strip():
            ap.error(f"{args.repo} has changes that the trial would throw away; use a clean throwaway checkout")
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
             "| arm | right | timed out / failed | steps | tool output read (tok) | peak context (tok) | tokens sent, whole run | seconds |",
             "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for arm in arms:
        rs = [r for r in results if r["arm"] == arm]
        if not rs:
            continue
        n = len(rs)
        avg = lambda k: round(sum(r[k] or 0 for r in rs) / n)      # noqa: E731
        lines.append(f"| {arm} | {sum(r['correct'] for r in rs)}/{n} | {sum(r['status'] != 'ok' for r in rs)} | "
                     f"{avg('steps')} | {avg('tool_output_tokens')} | {avg('peak_context_tokens')} | "
                     f"{round(sum(r.get('tokens_read') or 0 for r in rs) / n)} | {avg('seconds')} |")
    return "\n".join(lines)


if __name__ == "__main__":
    sys.exit(main())
