#!/usr/bin/env python3
"""The gate for large repositories: scale, answer size, and how many real usages are found.

Run it on a checkout before and after a change; with --baseline it exits 1 when a number got worse.
Nothing here needs a model or the TypeScript compiler, so it also runs on repositories too large for
`refs_oracle.js`. The price is a rougher truth: a file "uses" a symbol when the name occurs in its code
as a whole word (comments and strings removed). Symbols are sampled from exported classes, functions and
interfaces whose name is defined once and is at least 10 letters long, where that is almost always right.

  python bench/large_repo.py --repo <checkout> --out result.json
  python bench/large_repo.py --repo <checkout> --out after.json --baseline result.json

What is measured:
  scale       first index (seconds, peak memory, index size) and a re-check with nothing changed
  answers     the largest and slowest answer of each tool over a fixed set of probes
  usages      share of using files that `usages` reports - with the built-in reader alone and with
              every source that is present (code-review-graph, graphify, templates, ...)
  templates   Angular only: share of template uses of a component whose using file `usages` reports
  typo        one typo in a name: is the right symbol first / in the top 8 of `find`
"""
import argparse
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from intelligraph import scan_js                 # noqa: E402
from intelligraph.textutil import est_tokens     # noqa: E402

CODE_EXT = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".mts", ".cts")


def sh(args, cwd):
    return subprocess.run(args, cwd=cwd, capture_output=True, text=True, errors="replace").stdout


def measure_scale(repo, home):
    """Index in a child process so that time and peak memory are the tool's own."""
    env = dict(os.environ, INTELLIGRAPH_HOME=home, PYTHONPATH=ROOT)
    code = ("import json,sys,time\n"
            "from intelligraph.workspace import Workspace\n"
            "t=time.time(); ws=Workspace(sys.argv[1], use_config=False); st=ws.build(layers=False)[0]\n"
            "st['wall']=round(time.time()-t,2)\n"
            "try:\n import resource; st['peak_mb']=round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss/1024)\n"
            "except Exception: st['peak_mb']=None\n"
            "st['db']=ws.indexes[0].db_path; print(json.dumps(st))\n")
    first = json.loads(subprocess.run([sys.executable, "-c", code, repo], env=env, capture_output=True,
                                      text=True, check=True).stdout.strip().splitlines()[-1])
    again = json.loads(subprocess.run([sys.executable, "-c", code, repo], env=env, capture_output=True,
                                      text=True, check=True).stdout.strip().splitlines()[-1])
    return {"files": first["files"], "symbols": first["symbols"], "references": first["refs"],
            "first_index_seconds": first["wall"], "peak_memory_mb": first["peak_mb"],
            "index_mb": round(os.path.getsize(first["db"]) / 1048576),
            "recheck_seconds": again["wall"]}


def open_workspace(repo, home, layers):
    os.environ["INTELLIGRAPH_HOME"] = home
    from intelligraph.workspace import Workspace
    ws = Workspace(repo, use_config=False)
    t = time.time()
    st = ws.build(layers=layers)[0]
    return ws, st, round(time.time() - t, 2)


def sample_symbols(idx, n, seed, same_as=None):
    """`same_as`: the [path, name] list of an earlier run. A change to which files count as product
    code changes the pool the sample is drawn from, and two runs on different samples say nothing
    about each other - so a run against a baseline asks about the baseline's symbols."""
    cols = "s.id, s.name, s.qname, s.kind, s.file_id, s.line, s.end, s.parent, s.exported, f.path"
    rows = idx.conn().execute(
        f"""SELECT {cols}
           FROM symbols s JOIN files f ON f.id=s.file_id
           WHERE s.exported=1 AND s.layer='scan' AND s.kind IN ('class','function','interface')
             AND length(s.name)>=10 AND f.role=0 AND f.path NOT LIKE '%.d.ts' AND f.lang IN ('ts','tsx','js','jsx')
             AND (SELECT count(*) FROM symbols s2 WHERE s2.name=s.name AND s2.layer='scan')=1
           ORDER BY f.path, s.line""").fetchall()
    if same_as:
        picked = [idx.conn().execute(
            f"SELECT {cols} FROM symbols s JOIN files f ON f.id=s.file_id WHERE f.path=? AND s.name=?"
            " AND s.layer='scan' AND s.exported=1 ORDER BY s.line LIMIT 1", (path, name)).fetchone()
            for path, name in same_as]
        return [r for r in picked if r is not None], len(rows)
    rnd = random.Random(seed)
    return rnd.sample(rows, min(n, len(rows))), len(rows)


_code_cache = {}


def code_of(repo, rel):
    if rel not in _code_cache:
        try:
            with open(os.path.join(repo, rel), encoding="utf-8", errors="replace") as f:
                _code_cache[rel] = scan_js.strip_code(f.read())
        except OSError:
            _code_cache[rel] = ""
    return _code_cache[rel]


def using_files(repo, name, own):
    """Files whose code (not comments, not strings) contains the name as a whole word."""
    globs = ["*" + e for e in CODE_EXT]
    cand = [p for p in sh(["git", "grep", "-lw", "-e", name, "--"] + globs, repo).split("\n") if p and p != own]
    pat = re.compile(r"(?<![\w$])" + re.escape(name) + r"(?![\w$])")
    return {p for p in cand if pat.search(code_of(repo, p))}


def reported_files(eng, idx, row):
    return {s["path"] for s in eng._collect_refs(idx, row)["sites"] if s["idx"] is idx}


def measure_usages(repo, ws, sample):
    idx, eng = ws.indexes[0], ws.engine
    truth_n = found = perfect = used = extra = 0
    missed = []
    for r in sample:
        truth = using_files(repo, r["name"], r["path"])
        if not truth:
            continue
        got = reported_files(eng, idx, r) - {r["path"]}
        used += 1
        truth_n += len(truth)
        found += len(got & truth)
        perfect += got >= truth
        extra += len(got - truth)
        for p in sorted(truth - got)[:3]:
            if len(missed) < 40:
                missed.append(f"{r['name']} <- {p}")
    return {"symbols": used, "using_files": truth_n, "found": found,
            "share": round(found / truth_n, 4) if truth_n else None,
            "symbols_with_every_file": perfect, "reported_but_not_in_text_search": extra, "missed_examples": missed}


_COMPONENT = re.compile(r"@Component\(\s*\{(.*?)\}\s*\)\s*(?:export\s+)?(?:default\s+)?(?:abstract\s+)?class\s+(\w+)", re.S)
_SELECTOR = re.compile(r"\bselector\s*:\s*[\"'`]([^\"'`]+)[\"'`]")
_TAG = re.compile(r"<([a-z][\w]*(?:-[\w]+)+)(?=[\s>/])")


def measure_templates(repo, ws):
    """Angular: every `<some-selector` in a template is a use of the component with that selector.
    The truth is read here straight from the files, independently of the index."""
    idx, eng = ws.indexes[0], ws.engine
    files = [p for p in sh(["git", "ls-files", "*.ts", "*.html"], repo).split("\n") if p]
    comp = {}            # element selector -> [(class, file)]
    owner_of = {}        # template file -> component file
    for f in files:
        if not f.endswith(".ts") or f.endswith((".spec.ts", ".stories.ts", ".d.ts")):
            continue
        try:
            text = open(os.path.join(repo, f), encoding="utf-8", errors="replace").read()
        except OSError:
            continue
        if "@Component" not in text:
            continue
        for m in _COMPONENT.finditer(text):
            sel = _SELECTOR.search(m.group(1))
            if sel:
                for part in sel.group(1).split(","):
                    part = part.strip()
                    if re.fullmatch(r"[a-z][\w-]*", part):
                        comp.setdefault(part, []).append((m.group(2), f))
            url = re.search(r"\btemplateUrl\s*:\s*[\"'`]([^\"'`]+)[\"'`]", m.group(1))
            if url:
                owner_of[os.path.normpath(os.path.join(os.path.dirname(f), url.group(1))).replace("\\", "/")] = f
    if len(comp) < 5:
        return None
    uses = {}            # selector -> template files
    for f in files:
        if f.endswith((".spec.ts", ".stories.ts", ".d.ts")):
            continue
        try:
            text = open(os.path.join(repo, f), encoding="utf-8", errors="replace").read()
        except OSError:
            continue
        if f.endswith(".ts"):
            if "template:" not in text:
                continue
            text = "\n".join(m.group(1) for m in re.finditer(r"\btemplate\s*:\s*`([^`]*)`", text))
        for t in set(_TAG.findall(text)):
            if t in comp and len(comp[t]) == 1:
                uses.setdefault(t, set()).add(f)
    c = idx.conn()
    total = listed = 0
    examples = []
    for sel, tfiles in sorted(uses.items()):
        cls, deff = comp[sel][0]
        row = c.execute("SELECT s.*, f.path FROM symbols s JOIN files f ON f.id=s.file_id WHERE s.name=? AND f.path=?",
                        (cls, deff)).fetchone()
        got = reported_files(eng, idx, row) if row else set()
        for tf in sorted(tfiles):
            own = tf if tf.endswith(".ts") else owner_of.get(tf, tf[:-5] + ".ts")
            if own == deff:
                continue
            total += 1
            ok = tf in got or own in got
            listed += ok
            if not ok and len(examples) < 25:
                examples.append(f"<{sel}> ({cls}) in {tf}")
    return {"components": len(comp), "template_uses": total, "listed": listed,
            "share": round(listed / total, 4) if total else None, "missed_examples": examples}


def _typo(rnd, n):
    i = rnd.randrange(2, len(n) - 1)
    k = rnd.choice("dst")
    if k == "d":
        return n[:i] + n[i + 1:]
    if k == "t":
        return n[:i] + n[i + 1] + n[i] + n[i + 2:]
    return n[:i] + ("x" if n[i] != "x" else "q") + n[i + 1:]


def measure_typo(ws, sample, seed):
    eng = ws.engine
    rnd = random.Random(seed)
    first = top = 0
    for r in sample:
        out = eng.find(_typo(rnd, r["name"]), limit=8)
        names = [m.group(1).split(".")[-1] for m in re.finditer(r"^\d+\. (\S+)", out, re.M)]
        first += bool(names) and names[0] == r["name"]
        top += r["name"] in names
    n = len(sample)
    return {"names": n, "first": round(first / n, 4), "top8": round(top / n, 4)}


def measure_answers(ws, sample):
    """Largest and slowest answer per tool. Probes: the most used symbols (the worst case for size),
    the sampled symbols, the repository map and its three largest directories."""
    from intelligraph.server import ToolHost
    host = ToolHost(ws)
    c = ws.indexes[0].conn()
    busy = [r[0] for r in c.execute(
        "SELECT s.name FROM refs r JOIN symbols s ON s.file_id=r.to_file AND s.qname=r.to_name"
        " WHERE s.parent='' AND length(s.name)>=6 GROUP BY s.id ORDER BY count(*) DESC LIMIT 15")]
    dirs = [r[0] for r in c.execute(
        "SELECT substr(path, 1, instr(path, '/')-1) d FROM files WHERE instr(path,'/')>0 GROUP BY d ORDER BY count(*) DESC LIMIT 3")]
    names = busy + [r["name"] for r in sample[:35]]
    probes = ([("usages", {"symbol": n}) for n in names] + [("show", {"target": n}) for n in names]
              + [("find", {"query": n}) for n in names[:25]] + [("trace", {"source": n}) for n in names[:25]]
              + [("map", {"path": ""})] + [("map", {"path": d}) for d in dirs])
    out = {}
    for tool, params in probes:
        t = time.time()
        text = host.call(tool, params)
        ms = round((time.time() - t) * 1000)
        o = out.setdefault(tool, {"calls": 0, "max_tokens": 0, "max_ms": 0, "avg_tokens": 0})
        o["calls"] += 1
        o["max_tokens"] = max(o["max_tokens"], est_tokens(text))
        o["max_ms"] = max(o["max_ms"], ms)
        o["avg_tokens"] += est_tokens(text)
    for o in out.values():
        o["avg_tokens"] = round(o["avg_tokens"] / o["calls"])
    return out


# (path into the result, direction, tolerance) - what may not get worse
GATE = [
    (("usages", "reader_only", "share"), "up", 0.002),
    (("usages", "all_sources", "share"), "up", 0.002),
    (("templates", "share"), "up", 0.002),
    (("typo", "first"), "up", 0.01),
    (("typo", "top8"), "up", 0.01),
    (("answers", "usages", "max_tokens"), "down", 60),
    (("answers", "show", "max_tokens"), "down", 60),
    (("answers", "find", "max_tokens"), "down", 60),
    (("answers", "map", "max_tokens"), "down", 60),
    (("scale", "first_index_seconds"), "down_ratio", 1.35),
    (("scale", "peak_memory_mb"), "down_ratio", 1.35),
    (("scale", "recheck_seconds"), "down_ratio", 3.0),
]


def _get(d, path):
    for k in path:
        if not isinstance(d, dict) or d.get(k) is None:
            return None
        d = d[k]
    return d


def compare(new, old):
    worse = []
    for path, how, tol in GATE:
        a, b = _get(old, path), _get(new, path)
        if a is None or b is None:
            continue
        bad = (b < a - tol) if how == "up" else (b > a + tol) if how == "down" else (b > a * tol + 0.3)
        mark = "WORSE" if bad else "ok"
        print(f"  {'.'.join(path):34s} {a} -> {b}  {mark}")
        if bad:
            worse.append(".".join(path))
    return worse


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--repo", required=True)
    ap.add_argument("--out")
    ap.add_argument("--baseline", help="an earlier result; exit 1 if a gated number got worse")
    ap.add_argument("--symbols", type=int, default=300)
    ap.add_argument("--seed", type=int, default=11)
    ap.add_argument("--skip-scale", action="store_true", help="do not time a fresh index (slow on very large repositories)")
    args = ap.parse_args()
    repo = os.path.abspath(args.repo)
    res = {"repo": os.path.basename(repo), "commit": sh(["git", "rev-parse", "--short", "HEAD"], repo).strip(),
           "code_files": len([p for p in sh(["git", "ls-files"], repo).split("\n") if p.endswith(CODE_EXT)]),
           "html_files": len([p for p in sh(["git", "ls-files", "*.html"], repo).split("\n") if p])}
    tmp = tempfile.mkdtemp(prefix="ig-large-")
    try:
        if not args.skip_scale:
            res["scale"] = measure_scale(repo, os.path.join(tmp, "scale"))
            print("scale:", res["scale"], flush=True)
        ws, st, _ = open_workspace(repo, os.path.join(tmp, "reader"), layers=False)
        same_as = None
        if args.baseline:
            with open(args.baseline, encoding="utf-8") as f:
                same_as = (json.load(f).get("sample") or {}).get("names")
        sample, pool = sample_symbols(ws.indexes[0], args.symbols, args.seed, same_as)
        res["sample"] = {"symbols": len(sample), "of": pool, "seed": args.seed,
                         "same_as_baseline": bool(same_as), "names": [[r["path"], r["name"]] for r in sample]}
        res["usages"] = {"reader_only": measure_usages(repo, ws, sample)}
        print("usages, reader only:", {k: v for k, v in res["usages"]["reader_only"].items() if k != "missed_examples"}, flush=True)
        ws2, st2, secs = open_workspace(repo, os.path.join(tmp, "all"), layers=True)
        res["sources"] = {"present": st2.get("layers", "scan"), "index_seconds_with_sources": secs}
        res["usages"]["all_sources"] = measure_usages(repo, ws2, sample)
        print("usages, all sources (" + res["sources"]["present"] + "):",
              {k: v for k, v in res["usages"]["all_sources"].items() if k != "missed_examples"}, flush=True)
        tpl = measure_templates(repo, ws2)
        if tpl:
            res["templates"] = tpl
            print("templates:", {k: v for k, v in tpl.items() if k != "missed_examples"}, flush=True)
        res["typo"] = measure_typo(ws2, sample, args.seed)
        print("typo:", res["typo"], flush=True)
        res["answers"] = measure_answers(ws2, sample)
        print("answers:", res["answers"], flush=True)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump(res, f, indent=1)
    if args.baseline:
        with open(args.baseline, encoding="utf-8") as f:
            old = json.load(f)
        print("against", args.baseline)
        worse = compare(res, old)
        if worse:
            print("WORSE:", ", ".join(worse))
            return 1
        print("nothing got worse")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
