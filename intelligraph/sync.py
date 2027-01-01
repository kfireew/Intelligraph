"""Download what a pod built for a project.

A pod (the web service in `backend/`) clones repositories, indexes them and
can also run code-review-graph and graphify on them. `sync` fetches:

  * the project's snapshot index — saved under `~/.intelligraph/remote/` and
    listed in `.intelligraph.json`, so the repository can be searched and read
    through the local tools without being checked out here;
  * with `layers=True`, the pod's graph.db / graph.json — attached to the local
    index of the repository you are in, for when that same repository is
    checked out here and you want the extra layers without running the
    graph builders locally.
"""

from __future__ import annotations

import io
import json
import os
import re
import ssl
import urllib.error
import urllib.request
import zipfile

from .sources import layer_dir
from .workspace import CONFIG_NAME, home_dir, load_config

MAX_DOWNLOAD = 2_000_000_000


def _download(pod: str, project, token: str = "", insecure: bool = False, timeout: float = 300.0) -> bytes:
    url = f"{pod.rstrip('/')}/projects/{project}/sync"
    if not url.startswith(("http://", "https://")):
        raise ValueError("pod must be an http(s) URL")
    req = urllib.request.Request(url, headers={"X-MCP-Token": token} if token else {})
    ctx = None
    if url.startswith("https://") and insecure:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            data = resp.read(MAX_DOWNLOAD + 1)
    except urllib.error.HTTPError as e:
        detail = e.read(300).decode("utf-8", "replace")
        raise RuntimeError(f"pod answered {e.code} for {url}: {detail}") from None
    except (urllib.error.URLError, OSError) as e:
        raise RuntimeError(f"cannot reach {url}: {getattr(e, 'reason', e)}") from None
    if len(data) > MAX_DOWNLOAD:
        raise RuntimeError("download larger than 2 GB - refusing")
    return data


def sync_from_pod(project_root: str, pod: str, project, token: str = "", name: str = "",
                  insecure: bool = False, layers_for=None, register: bool = True) -> dict:
    """Fetch a project's artifacts. Returns what was stored where."""
    data = _download(pod, project, token, insecure)
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise RuntimeError("the pod did not return a zip archive (wrong URL or not signed in?)") from None
    names = set(zf.namelist())
    meta = {}
    if "metadata.json" in names:
        try:
            meta = json.loads(zf.read("metadata.json").decode("utf-8"))
        except ValueError:
            meta = {}
    label = name or str(meta.get("project_name") or f"project-{project}")
    label = re.sub(r"[^A-Za-z0-9._-]+", "-", label).strip("-.") or f"project-{project}"
    info = {"project": label, "stored": []}

    if "intelligraph.db" in names:
        dest_dir = os.path.join(home_dir(), "remote")
        os.makedirs(dest_dir, exist_ok=True)
        dest = os.path.join(dest_dir, f"{label}.db")
        tmp = dest + ".part"
        with open(tmp, "wb") as f:
            f.write(zf.read("intelligraph.db"))
        os.replace(tmp, dest)
        for suffix in ("-wal", "-shm"):             # leftovers of the snapshot this one replaces
            try:
                os.remove(dest + suffix)
            except OSError:
                pass
        info["snapshot"] = dest
        info["stored"].append(dest)
        info["revision"] = _stamp(dest, pod, project)
        if register:
            info["registered_in"] = _register(project_root, dest, pod, project)
    else:
        info["note"] = "the pod has no index for this project yet (rebuild or pull it on the pod)"

    if layers_for is not None:
        ldir = layer_dir(layers_for)
        os.makedirs(ldir, exist_ok=True)
        for member in ("graph.db", "graph.json"):
            if member in names:
                with open(os.path.join(ldir, member), "wb") as f:
                    f.write(zf.read(member))
                info["stored"].append(os.path.join(ldir, member))
    return info


def _stamp(snapshot_path: str, pod: str, project) -> str:
    """Note inside the snapshot where it came from; returns the branch/commit it holds."""
    import sqlite3
    try:
        c = sqlite3.connect(snapshot_path)
        try:
            c.executemany("INSERT OR REPLACE INTO meta VALUES(?, ?)",
                          [("pod", pod.rstrip("/")), ("pod_project", str(project))])
            c.commit()
            got = dict(c.execute("SELECT key, value FROM meta WHERE key IN ('branch', 'commit')").fetchall())
        finally:
            c.close()
    except sqlite3.Error:
        return ""
    branch, commit = got.get("branch") or "", (got.get("commit") or "")[:7]
    return f"{branch} @ {commit}" if branch and commit else branch or commit


def _register(project_root: str, snapshot_path: str, pod: str = "", project="") -> str:
    """List the snapshot in the project's .intelligraph.json, with where it came from so that
    `intelligraph sync` can refresh it later. The token is never stored."""
    cfg_path = os.path.join(project_root, CONFIG_NAME)
    cfg = load_config(project_root)
    snaps = [s for s in (cfg.get("snapshots") or []) if s]
    home = os.path.expanduser("~")
    shown = snapshot_path
    if snapshot_path.startswith(home + os.sep):
        shown = "~/" + snapshot_path[len(home) + 1:].replace(os.sep, "/")

    def path_of(s):
        return os.path.abspath(os.path.expanduser(s if isinstance(s, str) else str(s.get("path") or "")))

    entry = {"path": shown, "pod": pod.rstrip("/"), "project": project} if pod else shown
    kept = [s for s in snaps if path_of(s) != os.path.abspath(snapshot_path)]
    old = [s for s in snaps if path_of(s) == os.path.abspath(snapshot_path)]
    if old and isinstance(old[0], dict) and isinstance(entry, dict) and old[0].get("name"):
        entry["name"] = old[0]["name"]
    if not old or old[0] != entry:
        cfg["snapshots"] = kept + [entry]
        with open(cfg_path, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2)
            f.write("\n")
    return cfg_path


def refresh_all(project_root: str, token: str = "", insecure: bool = False) -> list[dict]:
    """Download again every snapshot that remembers its pod. One entry per snapshot:
    the sync result, or {"project", "error"}."""
    out = []
    for s in load_config(project_root).get("snapshots") or []:
        if not isinstance(s, dict) or not s.get("pod") or s.get("project") in (None, ""):
            continue
        label = os.path.splitext(os.path.basename(str(s.get("path") or "")))[0]
        try:
            out.append(sync_from_pod(project_root, s["pod"], s["project"], token=token, name=label,
                                     insecure=insecure))
        except (RuntimeError, ValueError) as e:
            out.append({"project": label, "error": str(e)})
    return out
