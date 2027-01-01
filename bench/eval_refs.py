#!/usr/bin/env python3
"""Line-level check of `usages` against the TypeScript language service.

run_benchmark.py scores which *files* are reported; this scores every reported
*line*, for the index and for a `grep -rnw` baseline, tests included.

usage:
  node bench/refs_oracle.js <repo> 200 11 oracle.json
  python bench/eval_refs.py --repo <repo> --oracle oracle.json [--worst 20]
"""
import argparse
import json
import os
import re
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from intelligraph.index import Index          # noqa: E402
from intelligraph.query import Engine         # noqa: E402
from intelligraph.textutil import est_tokens  # noqa: E402


def prf(tp, fp, fn):
    return (tp / (tp + fp) if tp + fp else 1.0), (tp / (tp + fn) if tp + fn else 1.0)


def run(root, oracle_path, with_sources=False):
    with open(oracle_path, encoding="utf-8") as f:
        oracle = json.load(f)
    name = os.path.basename(os.path.abspath(root))
    idx = Index(root, os.path.join(tempfile.mkdtemp(prefix="ig-eval-"), "index.db"), name)
    idx.build()
    if with_sources:
        from intelligraph import sources
        print("sources:", sources.ingest_all(idx), {d["name"]: d["stats"] for d in sources.describe(idx) if d["present"]})
    eng = Engine([idx])
    c = idx.conn()
    agg = {k: [0, 0, 0] for k in ("file", "line", "grep_file", "grep_line")}
    tok_usages = tok_grep = found_defs = perfect = n = 0
    worst = []
    for s in oracle["symbols"]:
        row = c.execute(
            "SELECT s.*, f.path, f.role FROM symbols s JOIN files f ON f.id=s.file_id "
            "WHERE f.path=? AND s.name=? AND s.parent=?",
            (s["file"], s["name"], s.get("parent") or "")).fetchone()
        truth = set(s["refs"])
        tfiles = {t.rsplit(":", 1)[0] for t in truth}
        n += 1
        if row is None:
            agg["file"][2] += len(tfiles)
            agg["line"][2] += len(truth)
            worst.append((s["name"], s["file"], "definition not indexed"))
            mine = set()
        else:
            found_defs += 1
            refs = eng._collect_refs(idx, row)
            # the compiler truth leaves import and re-export lines out, so they are left out here too
            mine = {f"{x['path']}:{x['line']}" for x in refs["sites"] if x["kind"] != "reexport"}
        mfiles = {m.rsplit(":", 1)[0] for m in mine}
        for key, a, b in (("file", mfiles, tfiles), ("line", mine, truth)):
            agg[key][0] += len(a & b)
            agg[key][1] += len(a - b)
            agg[key][2] += len(b - a)
        if mfiles == tfiles:
            perfect += 1
        elif row is not None:
            worst.append((s["name"], s["file"],
                          f"missed {sorted(tfiles - mfiles)[:3]} extra {sorted(mfiles - tfiles)[:3]}"))
        # what the agent would actually be sent
        q = f"{s['parent']}.{s['name']}" if s.get("parent") else s["name"]
        tok_usages += est_tokens(eng.usages(f"{s['file']}#{q}", tests=True, limit=40))
        g = subprocess.run(
            ["grep", "-rnw", "--include=*.ts", "--include=*.tsx", "--exclude-dir=node_modules",
             "--exclude-dir=.git", s["name"], "."], cwd=root, capture_output=True, text=True).stdout
        tok_grep += est_tokens(g)
        glines = set()
        for ln in g.splitlines():
            m = re.match(r"\./(.+?):(\d+):(.*)$", ln)
            if not m or re.match(r"\s*(import|export)\b.*\bfrom\b", m.group(3)):
                continue
            if m.group(1) == s["file"] and int(m.group(2)) == s["line"]:
                continue
            glines.add(f"{m.group(1)}:{m.group(2)}")
        gfiles = {x.rsplit(":", 1)[0] for x in glines}
        for key, a, b in (("grep_file", gfiles, tfiles), ("grep_line", glines, truth)):
            agg[key][0] += len(a & b)
            agg[key][1] += len(a - b)
            agg[key][2] += len(b - a)
    res = {"repo": name, "symbols": n, "definitions_found": found_defs, "file_sets_identical": perfect,
           "tokens_usages_avg": round(tok_usages / max(n, 1)), "tokens_grep_avg": round(tok_grep / max(n, 1))}
    for k, (tp, fp, fn) in agg.items():
        p, r = prf(tp, fp, fn)
        res[k] = {"precision": round(p, 3), "recall": round(r, 3), "tp": tp, "fp": fp, "fn": fn}
    return res, worst


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", required=True)
    ap.add_argument("--oracle", required=True)
    ap.add_argument("--worst", type=int, default=0, help="print this many symbols whose file sets differ")
    ap.add_argument("--out")
    ap.add_argument("--sources", action="store_true",
                    help="also read the other sources present in the checkout (code-review-graph, graphify, ...)")
    a = ap.parse_args()
    result, bad = run(a.repo, a.oracle, a.sources)
    print(json.dumps(result, indent=1))
    for w in bad[:a.worst]:
        print("  ", w)
    if a.out:
        with open(a.out, "w", encoding="utf-8") as f:
            json.dump(result, f, indent=1)
