#!/usr/bin/env python3
"""Token-cost and accuracy benchmark.

Ground truth comes from the TypeScript language service (refs_oracle.js), not
from this project. For a random sample of exported symbols it compares three
ways an agent can answer the same questions:

  new       this package's tools (find / show / usages)
  baseline  no index: `grep -rnw` + reading the defining file (first 2000 lines)
  old       the previous MCP tools (search / node / impact), optional

Tasks:
  locate   find where the symbol is defined
  read     get the symbol's source in front of the model
  usages   list the files that use the symbol (scored against the oracle)

usage:
  node bench/refs_oracle.js <repo> 200 11 oracle.json
  ORACLE_MEMBERS=1 node bench/refs_oracle.js <repo> 150 5 oracle-members.json     # class methods instead
  python bench/run_benchmark.py --repo <repo> --oracle oracle.json [--old-engine <old backend dir>] [--out result.json]
"""
import argparse
import contextlib
import io
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from intelligraph.index import Index, file_role, ROLE_TEST      # noqa: E402
from intelligraph.query import Engine                           # noqa: E402
from intelligraph.textutil import est_tokens                    # noqa: E402

LOC_RE = re.compile(r"([\w@./\[\]()$+-]+\.(?:tsx?|jsx?|mjs|cjs)):(\d+)(?:-(\d+))?")
PATH_RE = re.compile(r"[\w@./\[\]()$+-]+\.(?:tsx?|jsx?|mjs|cjs)\b")


def located(text: str, file: str, line: int) -> bool:
    for m in LOC_RE.finditer(text):
        if m.group(1).endswith(file) or file.endswith(m.group(1)):
            a = int(m.group(2))
            b = int(m.group(3) or a)
            if a - 3 <= line <= b:
                return True
    return False


def files_in(text: str, known: set) -> set:
    out = set()
    # expand dir/{a.ts,b.ts} groups
    for m in re.finditer(r"([\w@./\[\]()$+-]*)\{([^{}]+)\}", text):
        for base in m.group(2).split(","):
            p = (m.group(1) + base).lstrip("./")
            if p in known:
                out.add(p)
    for m in PATH_RE.finditer(text):
        p = m.group(0).lstrip("./")
        if p in known:
            out.add(p)
    return out


class Timeout(Exception):
    pass


def _alarm(*_):
    raise Timeout()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", required=True)
    ap.add_argument("--oracle", required=True)
    ap.add_argument("--old-engine", help="directory holding the previous intelligraph_mcp.py + crg_intelligence.py")
    ap.add_argument("--old-limit", type=int, default=60, help="symbols to run through the old engine")
    ap.add_argument("--out")
    args = ap.parse_args()
    repo = os.path.abspath(args.repo)
    oracle = json.load(open(args.oracle))
    symbols = oracle["symbols"]

    tmp = tempfile.mkdtemp(prefix="ig-bench-")
    idx = Index(repo, os.path.join(tmp, "index.db"))
    t0 = time.time()
    stats = idx.build()
    build_s = time.time() - t0
    eng = Engine([idx])
    known = {r["path"] for r in idx.conn().execute("SELECT path FROM files")}

    old = None
    if args.old_engine:
        sys.path.insert(0, os.path.abspath(args.old_engine))
        cwd = os.getcwd()
        os.chdir(repo)
        argv, sys.argv = sys.argv, ["x"]
        import intelligraph_mcp as old              # noqa: E402
        sys.argv = argv
        old.REPO_DIR = repo
        provider = old._get_provider(os.path.join(repo, ".code-review-graph", "graph.db"), None)
        assert provider.is_available(), "build the code-review-graph database first"
        os.chdir(cwd)

    def old_call(name, a):
        buf = io.StringIO()
        signal.signal(signal.SIGALRM, _alarm)
        signal.alarm(30)
        try:
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                out = str(old._dispatch(name, a, provider))
        except Timeout:
            out = "[timeout after 30s]"
        except BaseException as e:             # the old dispatcher may raise or exit
            out = f"[error {type(e).__name__}: {e}]"
        finally:
            signal.alarm(0)
        return out.replace(repo + "/", "")      # do not charge the old engine for absolute paths

    acc = {k: {"locate_ok": 0, "locate_tok": 0, "read_tok": 0, "usage_tok": 0, "tp": 0, "fp": 0, "fn": 0,
               "n": 0, "errors": 0, "seconds": 0.0} for k in ("new", "baseline", "old")}
    for i, s in enumerate(symbols):
        name, dfile, dline = s["name"], s["file"], s["line"]
        truth_files = {r.rsplit(":", 1)[0] for r in s["refs"]}
        truth_prod = {f for f in truth_files if file_role(f) != ROLE_TEST}

        # ── new ──
        a = acc["new"]
        t = time.time()
        qn = f"{s['parent']}.{name}" if s.get("parent") else name
        out = eng.find(qn)
        a["locate_tok"] += est_tokens(out)
        a["locate_ok"] += located(out, dfile, dline)
        out = eng.show(f"{dfile}#{qn}")
        a["read_tok"] += est_tokens(out)
        out = eng.usages(f"{dfile}#{qn}")
        a["usage_tok"] += est_tokens(out)
        got = files_in(out, known) - {dfile}
        want = truth_prod - {dfile}
        a["tp"] += len(got & want); a["fp"] += len(got - want - truth_files); a["fn"] += len(want - got)
        a["seconds"] += time.time() - t
        a["n"] += 1

        # ── baseline: grep + read the file ──
        a = acc["baseline"]
        t = time.time()
        g = subprocess.run(["grep", "-rnw", "--include=*.ts", "--include=*.tsx", "--include=*.js", "--include=*.jsx",
                            "--exclude-dir=node_modules", "--exclude-dir=.git", name, "."],
                           cwd=repo, capture_output=True, text=True, errors="replace").stdout
        a["locate_tok"] += est_tokens(g)
        a["locate_ok"] += located(g.replace(":", ":", 1), dfile, dline) or f"{dfile}:{dline}:" in g
        try:
            with open(os.path.join(repo, dfile), encoding="utf-8", errors="replace") as f:
                body = "".join(f.readlines()[:2000])
        except OSError:
            body = ""
        a["read_tok"] += est_tokens(body)
        a["usage_tok"] += est_tokens(g)
        got = {m.group(1) for m in re.finditer(r"^\./(.+?):\d+:", g, re.M)} - {dfile}
        want = truth_files - {dfile}
        a["tp"] += len(got & want); a["fp"] += len(got - want); a["fn"] += len(want - got)
        a["seconds"] += time.time() - t
        a["n"] += 1

        # ── old engine ──
        if old is not None and i < args.old_limit:
            a = acc["old"]
            t = time.time()
            out = old_call("search", {"query": name})
            a["errors"] += out.startswith("[")
            a["locate_tok"] += est_tokens(out)
            ok = located(out, dfile, dline)
            a["locate_ok"] += ok
            # read = the search result plus the lines of the range it pointed at (if it found one)
            rng = 0
            for m in LOC_RE.finditer(out):
                if m.group(1).endswith(dfile) and m.group(3):
                    lo, hi = int(m.group(2)), int(m.group(3))
                    if lo - 3 <= dline <= hi:
                        try:
                            with open(os.path.join(repo, dfile), encoding="utf-8", errors="replace") as f:
                                rng = est_tokens("".join(f.readlines()[lo - 1:hi]))
                        except OSError:
                            pass
                        break
            if not rng:      # nothing usable: the agent falls back to reading the file
                try:
                    with open(os.path.join(repo, dfile), encoding="utf-8", errors="replace") as f:
                        rng = est_tokens("".join(f.readlines()[:2000]))
                except OSError:
                    rng = 0
            a["read_tok"] += est_tokens(out) + rng
            out = old_call("impact", {"name": name})
            a["errors"] += out.startswith("[")
            a["usage_tok"] += est_tokens(out)
            got = files_in(out, known) - {dfile}
            want = truth_prod - {dfile}
            a["tp"] += len(got & want); a["fp"] += len(got - want - truth_files); a["fn"] += len(want - got)
            a["seconds"] += time.time() - t
            a["n"] += 1

    result = {"repo": os.path.basename(repo), "files_indexed": stats["files"], "index_build_seconds": round(build_s, 2),
              "symbols_sampled": len(symbols), "approaches": {}}
    for k, a in acc.items():
        n = a["n"]
        if not n:
            continue
        p = a["tp"] / (a["tp"] + a["fp"]) if a["tp"] + a["fp"] else 1.0
        r = a["tp"] / (a["tp"] + a["fn"]) if a["tp"] + a["fn"] else 1.0
        result["approaches"][k] = {
            "symbols": n,
            "locate_success": round(a["locate_ok"] / n, 3), "locate_tokens_avg": round(a["locate_tok"] / n),
            "read_tokens_avg": round(a["read_tok"] / n),
            "usages_tokens_avg": round(a["usage_tok"] / n),
            "usages_file_recall": round(r, 3), "usages_file_precision": round(p, 3),
            "errors": a["errors"], "ms_per_symbol": round(1000 * a["seconds"] / n, 1),
        }
    text = json.dumps(result, indent=1)
    print(text)
    if args.out:
        with open(args.out, "w") as f:
            f.write(text + "\n")


if __name__ == "__main__":
    main()
