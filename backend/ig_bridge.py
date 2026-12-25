"""Bridge between the pod (Flask app) and the `intelligraph` package.

The pod deletes a cloned repository once its graphs are built, so each project
gets a *snapshot* index (`<artifacts>/<pid>/intelligraph.db`) that carries the
source text it needs. Chat and documentation are served from that index.
"""

from __future__ import annotations

import os
import sys
import threading

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from intelligraph import chat, docs, layers          # noqa: E402
from intelligraph.index import Index                 # noqa: E402
from intelligraph.query import Engine                # noqa: E402

_engines: dict = {}
_lock = threading.Lock()


def index_path(artifacts_dir: str, pid) -> str:
    return os.path.join(artifacts_dir, str(pid), "intelligraph.db")


def build_project_index(pid, proj: dict, repo_dir: str, artifacts_dir: str) -> dict:
    """Index a freshly cloned repository. Call while `repo_dir` still exists
    (before artifacts are relocated and the checkout is removed)."""
    path = index_path(artifacts_dir, pid)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    idx = Index(repo_dir, path, name=str(proj.get("name") or f"project-{pid}"), snapshot=True)
    stats = idx.build(full=True)
    stats["layers"] = layers.ingest_all(idx)
    docs.harvest_summaries(idx)
    idx.close()
    proj["ig_index_path"] = path
    proj["ig_root"] = repo_dir
    with _lock:
        _engines.pop(pid, None)
    return stats


def resolve_index_path(pid, proj: dict, artifacts_dir: str) -> str:
    """Where the project's index is now. The path stored with the project goes stale when the
    data volume is mounted somewhere else, so the current artifacts directory is tried first."""
    here = index_path(artifacts_dir, pid)
    stored = proj.get("ig_index_path") or ""
    if os.path.isfile(here) or not stored or not os.path.isfile(stored):
        return here
    return stored


def engine_for(pid, proj: dict, artifacts_dir: str):
    """Query engine for a project, or None when it has no index yet."""
    path = resolve_index_path(pid, proj, artifacts_dir)
    root = proj.get("repo_dir") or proj.get("ig_root") or proj.get("original_repo_dir") or ""
    if not os.path.isfile(path):
        if root and os.path.isdir(root):
            build_project_index(pid, proj, root, artifacts_dir)
        else:
            return None
    try:
        stamp = os.path.getmtime(path)
    except OSError:
        return None
    with _lock:
        cached = _engines.get(pid)
        if cached and cached[0] == stamp:
            return cached[1]
    idx = Index(root or os.path.join(os.path.dirname(path), "_checkout"), path,
                name=str(proj.get("name") or f"project-{pid}"))
    eng = Engine([idx])
    with _lock:
        _engines[pid] = (stamp, eng)
    return eng


def evidence_for(pid, proj: dict, artifacts_dir: str, prompt: str, history: list | None, budget_tokens: int = 2200):
    eng = engine_for(pid, proj, artifacts_dir)
    if eng is None:
        return None
    return chat.build_evidence(eng, prompt, history, budget_tokens=budget_tokens)


def write_docs(pid, proj: dict, artifacts_dir: str) -> dict:
    """Generate the Markdown documentation; returns {relative_name: markdown}."""
    eng = engine_for(pid, proj, artifacts_dir)
    if eng is None:
        return {}
    out_dir = os.path.join(artifacts_dir, str(pid), "docs")
    files = docs.generate(eng.indexes[0], out_dir)
    result = {}
    for f in files:
        with open(f, encoding="utf-8") as fh:
            result[os.path.relpath(f, out_dir).replace(os.sep, "/")] = fh.read()
    return result
