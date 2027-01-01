"""Build the optional graphs of a repository - when the tools for it are there.

The index never needs these graphs: TypeScript, JavaScript and Python are read by
the built-in scanners. Two outside tools can add to it (see `sources.py`):

  code-review-graph   symbols and call edges for languages the scanners do not
                      parse (Java, Go, C#, ...), calls it resolved that the
                      scanners had only by name, and execution flows for `map`
  graphify            usages in files where the scanners had none, and named
                      areas of the codebase for `map`

Nothing may be assumed about the machine this runs on - it is meant for networks
without internet access, where nobody can say in advance which packages are
installed. So each tool is looked for (on PATH, next to the running Python, as an
importable module), run if found, and skipped with the reason if not. A tool that
is missing, fails or runs out of time never stops the others or the index.

Only the standard library is used here.
"""
from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import time

# What each tool is called, how it is started, and what it leaves behind.
BUILDERS = {
    "crg": {
        "title": "code-review-graph", "exe": "code-review-graph", "module": "code_review_graph",
        "package": "code-review-graph", "args": ["build"], "out": ".code-review-graph/graph.db",
        "adds": "other languages (Java, Go, C#, ...) and execution flows",
    },
    "graphify": {
        "title": "graphify", "exe": "graphify", "module": "graphify",
        "package": "graphifyy", "args": ["update", "."], "out": "graphify-out/graph.json",
        "adds": "named areas of the codebase",
    },
}
DEFAULT_TIMEOUT = 900

# Generated and bundled files that only bloat a graph. Written for code-review-graph when the
# repository has no ignore file of its own; an existing file is never touched.
CRG_IGNORE = """\
# Written by `intelligraph graphs`: keeps build output out of the graph. Edit freely.
node_modules/**
dist/**
build/**
out/**
coverage/**
.angular/**
.nuxt/**
.cache/**
.vite/**
webpack/**
**/generated/**
**/codegen/**
**/__generated__/**
*.chunk.js
*.bundle.js
*.min.js
*.umd.js
*.ngfactory.ts
*.ngstyle.ts
*.shim.ngstyle.ts
"""
GIT_EXCLUDES = (".code-review-graph/", "graphify-out/", ".code-review-graphignore")


def _python() -> str:
    return sys.executable or "python"


def _has_module(name: str) -> bool:
    try:
        return bool(importlib.util.find_spec(name) and importlib.util.find_spec(name + ".__main__"))
    except (ImportError, ValueError):
        return False


def locate(key: str) -> dict:
    """How to start a builder on this machine: {"cmd": [...], "how": str, "version": str}, or
    {"cmd": None, "why": str}. Looks on PATH, next to the running Python (a virtual environment
    that was not activated), and for an importable module."""
    b = BUILDERS[key]
    names = [b["exe"], b["exe"] + ".exe"] if os.name == "nt" else [b["exe"]]
    found = shutil.which(b["exe"])
    if not found:
        here = os.path.dirname(os.path.abspath(_python()))
        for d in (here, os.path.join(here, "Scripts"), os.path.join(here, "bin")):
            for n in names:
                p = os.path.join(d, n)
                if os.path.isfile(p) and os.access(p, os.X_OK):
                    found = p
                    break
            if found:
                break
    version = _version(b["package"])
    if found:
        return {"cmd": [found], "how": found, "version": version}
    if _has_module(b["module"]):
        return {"cmd": [_python(), "-m", b["module"]], "how": f"python -m {b['module']}", "version": version}
    return {"cmd": None, "why": f"no `{b['exe']}` command and no `{b['module']}` module on this machine"}


def _version(package: str) -> str:
    try:
        from importlib import metadata
        return metadata.version(package)
    except Exception:
        return ""


def _age(path: str) -> str:
    try:
        secs = max(0, time.time() - os.path.getmtime(path))
    except OSError:
        return ""
    if secs < 3600:
        return f"{int(secs // 60)} min old"
    if secs < 2 * 86400:
        return f"{int(secs // 3600)} h old"
    return f"{int(secs // 86400)} days old"


def check(root: str) -> list[dict]:
    """What is installed and which graphs already exist. Runs nothing."""
    out = []
    for key, b in BUILDERS.items():
        where = locate(key)
        path = os.path.join(root, b["out"])
        out.append({"key": key, "title": b["title"], "adds": b["adds"], "installed": bool(where["cmd"]),
                    "how": where.get("how", ""), "version": where.get("version", ""), "why": where.get("why", ""),
                    "graph": path if os.path.isfile(path) else "", "age": _age(path) if os.path.isfile(path) else ""})
    return out


def build(root: str, only: tuple = (), if_missing: bool = False, timeout: int = DEFAULT_TIMEOUT,
          env: dict | None = None) -> list[dict]:
    """Build the graphs of the repository at `root`. One result per builder:
    {"key", "title", "status", "detail", "seconds", "graph"} with status one of
    built / kept / not installed / failed / timed out / no output. Never raises for a builder."""
    results = []
    for key, b in BUILDERS.items():
        if only and key not in only:
            continue
        path = os.path.join(root, b["out"])
        res = {"key": key, "title": b["title"], "adds": b["adds"], "graph": "", "seconds": 0.0, "detail": ""}
        results.append(res)
        if if_missing and os.path.isfile(path):
            res.update(status="kept", graph=path, detail=f"already there, {_age(path)}")
            continue
        where = locate(key)
        if not where["cmd"]:
            res.update(status="not installed", detail=where["why"])
            if os.path.isfile(path):
                res.update(graph=path, detail=where["why"] + f"; using the graph that is there ({_age(path)})")
            continue
        if key == "crg":
            _write_if_absent(os.path.join(root, ".code-review-graphignore"), CRG_IGNORE)
        before = _stamp(path)
        t0 = time.time()
        run_env = dict(os.environ)
        # A builder must not sit waiting for a download on a network that has no internet.
        run_env.setdefault("HF_HUB_OFFLINE", "1")
        run_env.setdefault("TRANSFORMERS_OFFLINE", "1")
        run_env.setdefault("PYTHONIOENCODING", "utf-8")
        run_env.update(env or {})
        log = tempfile.NamedTemporaryFile("w+", suffix=f"-{key}.log", delete=False, encoding="utf-8", errors="replace")
        try:
            with log:
                proc = subprocess.run(where["cmd"] + b["args"], cwd=root, stdout=log, stderr=subprocess.STDOUT,
                                      stdin=subprocess.DEVNULL, timeout=timeout, env=run_env)
            res["seconds"] = round(time.time() - t0, 1)
            if proc.returncode != 0:
                res.update(status="failed", detail=f"exit code {proc.returncode}: {_tail(log.name)}")
            elif not os.path.isfile(path):
                res.update(status="no output", detail=f"ran, but wrote no {b['out']}: {_tail(log.name)}")
            else:
                res.update(status="built", graph=path,
                           detail="" if _stamp(path) != before else "ran; the graph was already up to date")
        except subprocess.TimeoutExpired:
            res.update(status="timed out", seconds=round(time.time() - t0, 1),
                       detail=f"stopped after {timeout} s (raise it with --timeout)")
        except OSError as e:
            res.update(status="failed", detail=f"could not start: {e}")
        finally:
            try:
                os.unlink(log.name)
            except OSError:
                pass
        if res["status"] != "built" and os.path.isfile(path):
            res["graph"] = path              # an older graph is still better than none
            res["detail"] += f"; using the graph that is there ({_age(path)})"
    if any(r["graph"] for r in results):
        _exclude_from_git(root)
    return results


def _stamp(path: str):
    try:
        s = os.stat(path)
        return (s.st_mtime_ns, s.st_size)
    except OSError:
        return None


def _tail(path: str, chars: int = 300) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            text = f.read()
    except OSError:
        return ""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    return " | ".join(lines[-3:])[-chars:]


def _write_if_absent(path: str, text: str):
    if os.path.exists(path):
        return
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
    except OSError:
        pass


def _exclude_from_git(root: str):
    """Keep the graphs out of `git status` without touching the repository's own .gitignore:
    `.git/info/exclude` is local to this checkout and is never committed."""
    info = os.path.join(root, ".git", "info")
    if not os.path.isdir(os.path.join(root, ".git")):
        return
    try:
        os.makedirs(info, exist_ok=True)
        path = os.path.join(info, "exclude")
        have = ""
        if os.path.isfile(path):
            with open(path, encoding="utf-8", errors="replace") as f:
                have = f.read()
        lines = {ln.strip() for ln in have.splitlines()}
        missing = [e for e in GIT_EXCLUDES if e not in lines and e.rstrip("/") not in lines]
        if missing:
            with open(path, "a", encoding="utf-8") as f:
                f.write(("" if have.endswith("\n") or not have else "\n") + "\n".join(missing) + "\n")
    except OSError:
        pass
