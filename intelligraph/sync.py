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

from .layers import layer_dir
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
        info["snapshot"] = dest
        info["stored"].append(dest)
        if register:
            info["registered_in"] = _register(project_root, dest)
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


def _register(project_root: str, snapshot_path: str) -> str:
    """List the snapshot in the project's .intelligraph.json (once)."""
    cfg_path = os.path.join(project_root, CONFIG_NAME)
    cfg = load_config(project_root)
    snaps = [s for s in (cfg.get("snapshots") or []) if s]
    home = os.path.expanduser("~")
    shown = snapshot_path
    if snapshot_path.startswith(home + os.sep):
        shown = "~/" + snapshot_path[len(home) + 1:].replace(os.sep, "/")
    known = {os.path.abspath(os.path.expanduser(s if isinstance(s, str) else str(s.get("path") or ""))) for s in snaps}
    if os.path.abspath(snapshot_path) not in known:
        snaps.append(shown)
        cfg["snapshots"] = snaps
        with open(cfg_path, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2)
            f.write("\n")
    return cfg_path
