"""
graphify-qa: thin pod server. Serves static UI, handles SSO (PKCE), relays LLM calls,
provides optional online MCP, and serves downloadable tools (MCP server, graph builder).

Usage: python app.py [--port 5050]
"""

import base64
import hashlib
import json
import os
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from datetime import datetime, timezone
from urllib.parse import urlencode, urlparse

import re
import requests
from flask import (Flask, Response, g, jsonify, redirect, render_template,
                   request, send_file, send_from_directory, session,
                   stream_with_context, url_for)

# ── Network mode: "closed" (default) or "open" ────────────────────
# closed = internal LLM hosts, SSL verify off, git sslVerify off (for closed network)
# open   = openrouter.ai + GitHub, SSL verify on, git sslVerify on (for public internet)
# Individual settings can still be overridden via their own env vars.
NETWORK_MODE = os.environ.get("INTELLIGRAPH_NETWORK_MODE", "closed").lower()

if NETWORK_MODE == "open":
    _DEFAULT_SSL_VERIFY = "true"
    _DEFAULT_ALLOWED_HOSTS = "openrouter.ai"
    _DEFAULT_GIT_SSL_VERIFY = "true"
else:
    _DEFAULT_SSL_VERIFY = "false"
    # No host is baked in: closed deployments allow the host of
    # INTELLIGRAPH_LLM_URL, or whatever LLM_ALLOWED_HOSTS lists.
    _DEFAULT_ALLOWED_HOSTS = (urlparse(os.environ.get("INTELLIGRAPH_LLM_URL", "")).hostname or "")
    _DEFAULT_GIT_SSL_VERIFY = "false"

# ── SSL: closed-network internal CAs ────────────────────────────
LLM_SSL_VERIFY = os.environ.get("LLM_SSL_VERIFY", _DEFAULT_SSL_VERIFY).lower() == "true"
GIT_SSL_VERIFY = os.environ.get("INTELLIGRAPH_GIT_SSL_VERIFY", _DEFAULT_GIT_SSL_VERIFY).lower() == "true"

# ── Site URL: used by GuidePanel to generate MCP configs. When set (e.g.
#    INTELLIGRAPH_SITE_URL=https://intelligraph.corp), the GuidePanel uses this
#    instead of window.location.origin — important for os4 routes / private links.
SITE_URL = os.environ.get("INTELLIGRAPH_SITE_URL", "")

# ── Verbose console logging ────────────────────────────────────
# Prints step-by-step progress to stdout so you can see exactly where
# the pipeline is (or where it got stuck). On by default.
# Set INTELLIGRAPH_VERBOSE=false to silence.
VERBOSE = os.environ.get("INTELLIGRAPH_VERBOSE", "true").lower() == "true"


def _vmsg(msg, *args):
    """Print a timestamped progress message to stdout (if VERBOSE)."""
    if not VERBOSE:
        return
    ts = datetime.now().strftime("%H:%M:%S")
    if args:
        try:
            msg = msg % args
        except Exception:
            pass
    print(f"[{ts}] {msg}", flush=True)
try:
    import urllib3
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
except Exception:
    pass

# ── App setup ────────────────────────────────────────────────────

TEMPLATES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "templates")
DOWNLOADS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "downloads")
STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
app = Flask(__name__, template_folder=TEMPLATES,
            static_folder=STATIC, static_url_path="/static")
REPO_DIR = os.environ.get("INTELLIGRAPH_REPO_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "repos"))
TEMP_DIR = os.environ.get("INTELLIGRAPH_TEMP", os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "temp"))
ARTIFACTS_DIR = os.environ.get("INTELLIGRAPH_ARTIFACTS_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "artifacts"))
os.makedirs(REPO_DIR, exist_ok=True)
os.makedirs(TEMP_DIR, exist_ok=True)
os.makedirs(ARTIFACTS_DIR, exist_ok=True)


def _rmtree_hard(path):
    """shutil.rmtree that handles Windows read-only .git files."""
    import stat
    def _on_error(func, p, exc_info):
        try:
            os.chmod(p, stat.S_IWRITE)
            func(p)
        except Exception:
            pass
    shutil.rmtree(path, onerror=_on_error)


def _cleanup_orphans():
    """Delete orphaned repo dirs and stale temp files on startup.
    Called lazily on first project access to avoid blocking import."""
    try:
        # Clean orphaned repo dirs (dirs in REPO_DIR not referenced by any project)
        if os.path.isdir(REPO_DIR):
            for entry in os.listdir(REPO_DIR):
                d = os.path.join(REPO_DIR, entry)
                if os.path.isdir(d):
                    _rmtree_hard(d)
        # Clean stale temp files older than 24h. The project database must never be among them: it
        # used to live in this directory, and a restart after a quiet day deleted every project.
        if os.path.isdir(TEMP_DIR):
            cutoff = time.time() - 86400
            keep = os.path.abspath(INTELLIGRAPH_DB) if INTELLIGRAPH_DB else ""
            for entry in os.listdir(TEMP_DIR):
                p = os.path.join(TEMP_DIR, entry)
                try:
                    if keep and os.path.abspath(p) in (keep, keep + "-wal", keep + "-shm", keep + "-journal"):
                        continue
                    if os.path.isfile(p) and os.path.getmtime(p) < cutoff:
                        os.unlink(p)
                except Exception:
                    pass
    except Exception:
        pass

# ── Nx MCP: repo_dir deleted after build; live Nx runs on the MCP server (host) ──
KEEP_REPO_AFTER_BUILD = False

# ── SSO enforcement ──────────────────────────────────────────────
# When true, mutating actions (clone, share, join, pull, delete) require SSO login.
# Read-only routes (GET /projects, graph-html, status) remain open so the UI loads.
REQUIRE_SSO = os.environ.get("INTELLIGRAPH_REQUIRE_SSO", "true").lower() == "true"

# Routes that require authentication when REQUIRE_SSO is true
_SSO_PROTECTED_METHODS = {"POST", "DELETE", "PATCH", "PUT"}
_SSO_PROTECTED_PREFIXES = (
    "/projects/clone",
    "/projects/<int:pid>/share",
    "/share/join",
    "/projects/<int:pid>/pull",
    "/projects/<int:pid>/token",
)
# Routes that are always open (auth, health, static, read-only)
_SSO_OPEN_PREFIXES = (
    "/auth/", "/status", "/diagnostics", "/assets/", "/static/",
    "/download/", "/projects/<int:pid>/graph-html",
    "/projects/<int:pid>/graph-data", "/projects/<int:pid>/crg-db",
    "/projects/<int:pid>/mcp-token", "/projects/<int:pid>/sync",
)
# ── SQLite persistence (optional) ──
def _default_db_path():
    """`data/intelligraph.db`, next to the artifacts. An installation that already has its database
    in the old place (the temp directory) keeps using it there."""
    old = os.path.join(TEMP_DIR, "intelligraph.db")
    if os.path.isfile(old):
        return old
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "intelligraph.db")


INTELLIGRAPH_DB = os.environ.get("INTELLIGRAPH_DB") or _default_db_path()

def _get_db():
    """Return SQLite connection. In-memory when INTELLIGRAPH_DB not set."""
    if INTELLIGRAPH_DB:
        os.makedirs(os.path.dirname(INTELLIGRAPH_DB) or ".", exist_ok=True)
        conn = sqlite3.connect(INTELLIGRAPH_DB, check_same_thread=False)
    else:
        conn = sqlite3.connect(":memory:", check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE IF NOT EXISTS projects (id INTEGER, user_key TEXT, data TEXT, PRIMARY KEY(user_key, id))")
    conn.execute("CREATE TABLE IF NOT EXISTS chats (id TEXT PRIMARY KEY, user_key TEXT, project_id INTEGER, role TEXT, content TEXT, created_at TEXT)")
    conn.execute("CREATE TABLE IF NOT EXISTS conversations (id TEXT PRIMARY KEY, project_id INTEGER, user_key TEXT, data TEXT, created_at TEXT, updated_at TEXT)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_conv_proj_user ON conversations(project_id, user_key)")
    conn.execute("CREATE TABLE IF NOT EXISTS uploads (user_key TEXT, project_id INTEGER, type TEXT, data TEXT, UNIQUE(user_key, project_id, type))")
    # Per-user fetch tokens (was per-project; migrated for shared projects)
    conn.execute("CREATE TABLE IF NOT EXISTS fetch_tokens_v2 (project_id INTEGER, user_key TEXT, token TEXT, created_at TEXT, PRIMARY KEY(project_id, user_key))")
    conn.execute("CREATE TABLE IF NOT EXISTS project_members (project_id INTEGER, user_key TEXT, joined_at TEXT, PRIMARY KEY(project_id, user_key))")
    conn.execute("CREATE TABLE IF NOT EXISTS project_share_keys (project_id INTEGER, share_key TEXT PRIMARY KEY, created_at TEXT)")
    conn.execute("CREATE TABLE IF NOT EXISTS mcp_tokens (project_id INTEGER, user_key TEXT, token TEXT, created_at TEXT, PRIMARY KEY(project_id, user_key))")
    conn.execute("CREATE TABLE IF NOT EXISTS query_logs (id TEXT PRIMARY KEY, project_id INTEGER, user_key TEXT, prompt TEXT, intent TEXT, strategy TEXT, context_tokens INTEGER, answer_tokens INTEGER, retrieval_mode TEXT, trace_id TEXT, created_at TEXT)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_qlog_proj ON query_logs(project_id)")
    conn.execute("CREATE TABLE IF NOT EXISTS feedback (id TEXT PRIMARY KEY, project_id INTEGER, user_key TEXT, trace_id TEXT, rating INTEGER, comment TEXT, created_at TEXT)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_fb_proj ON feedback(project_id)")
    conn.execute("CREATE TABLE IF NOT EXISTS query_log_params (trace_id TEXT PRIMARY KEY, embedding_weight REAL, budget_chars INTEGER, snippet_chars INTEGER, intent TEXT, created_at TEXT)")
    conn.execute("CREATE TABLE IF NOT EXISTS tuning_adjustments (project_id INTEGER, user_key TEXT, embedding_weight REAL, updated_at TEXT, PRIMARY KEY (project_id, user_key))")
    conn.execute("CREATE TABLE IF NOT EXISTS script_paths (project_id INTEGER, user_key TEXT, script_path TEXT, updated_at TEXT, PRIMARY KEY (project_id, user_key))")
    _migrate_fetch_tokens(conn)
    return conn

_db = None  # lazy init

def _db_conn():
    global _db
    if _db is None:
        _db = _get_db()
    return _db


def _enrich_community_labels(graphify_data, crg_db_path):
    """Match graphify communities to CRG communities by file overlap.

    CRG communities have meaningful names (e.g. 'graphify-extract', 'tests-file')
    generated during build. Graphify graph.json only stores integer community IDs.
    Returns {graphify_cid: crg_name} for all matchable communities.
    """
    if not crg_db_path or not os.path.exists(crg_db_path):
        return {}
    try:
        conn = sqlite3.connect(f"file:{crg_db_path}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        from os.path import commonpath
        crg_fps = [r[0] for r in conn.execute(
            "SELECT DISTINCT file_path FROM nodes WHERE file_path IS NOT NULL"
        ).fetchall()]
        if not crg_fps:
            return {}
        prefix = commonpath(crg_fps)
        crg_comms = {}
        for r in conn.execute(
            "SELECT c.id, c.name, n.file_path FROM communities c "
            "JOIN nodes n ON n.community_id = c.id WHERE n.file_path IS NOT NULL"
        ).fetchall():
            fp = (r["file_path"] or "").replace("\\", "/")
            rel = fp[len(prefix):].lstrip("/").replace("\\", "/")
            crg_comms.setdefault(r["id"], {"name": r["name"], "files": set()})["files"].add(rel)
        conn.close()
    except Exception:
        return {}
    gf_comm_files = {}
    for n in graphify_data.get("nodes", []):
        c = n.get("community")
        sf = (n.get("source_file") or "").replace("\\", "/")
        if c is not None and sf:
            gf_comm_files.setdefault(c, set()).add(sf)
    labels = {}
    for gf_cid, gf_files in gf_comm_files.items():
        best_name = None
        best_overlap = 0
        for data in crg_comms.values():
            overlap = len(gf_files & data["files"])
            if overlap > best_overlap:
                best_overlap = overlap
                best_name = data["name"]
        if best_name and best_overlap > 0:
            labels[gf_cid] = best_name
    return labels


# ── Token encryption (Fernet / AES-128-CBC + HMAC-SHA256) ──────────
_ENCRYPTION_SALT = b"intelligraph-token-encryption-v1"
_fernet = None

def _get_fernet():
    """Get or lazily create the Fernet instance for token encryption."""
    global _fernet
    if _fernet is None:
        from hashlib import pbkdf2_hmac
        import base64
        from cryptography.fernet import Fernet
        secret = app.secret_key.encode() if isinstance(app.secret_key, str) else app.secret_key
        key = base64.urlsafe_b64encode(pbkdf2_hmac("sha256", secret, _ENCRYPTION_SALT, 200_000, 32))
        _fernet = Fernet(key)
    return _fernet

def _encrypt_token(token):
    """Encrypt a token using Fernet (AES-128-CBC + HMAC-SHA256)."""
    if not token:
        return None
    try:
        return _get_fernet().encrypt(token.encode()).decode()
    except Exception as e:
        app.logger.warning("Token encryption failed: %s", e)
        return None

def _decrypt_token(encrypted):
    """Decrypt a Fernet-encrypted token."""
    if not encrypted:
        return None
    try:
        return _get_fernet().decrypt(encrypted.encode()).decode()
    except Exception:
        return None

def _migrate_fetch_tokens(conn):
    """One-time migration: old fetch_tokens table (per-project, XOR) → fetch_tokens_v2 (per-user, Fernet)."""
    try:
        # Check if old table exists
        tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
        if "fetch_tokens" not in tables:
            return
        # Check if migration already done
        migrated = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='fetch_tokens_migrated'").fetchone()
        if migrated:
            return
        rows = conn.execute("SELECT project_id, token, created_at FROM fetch_tokens").fetchall()
        for row in rows:
            try:
                # Old method: XOR with secret key
                old_key = app.secret_key
                plain = _xor_obfuscate(row["token"], old_key)
                # New: encrypt with Fernet
                encrypted = _encrypt_token(plain)
                conn.execute(
                    "INSERT OR REPLACE INTO fetch_tokens_v2(project_id, user_key, token, created_at) VALUES(?, ?, ?, ?)",
                    (row["project_id"], "local", encrypted, row["created_at"] or datetime.now(timezone.utc).isoformat())
                )
            except Exception:
                pass
        conn.execute("CREATE TABLE fetch_tokens_migrated (done INTEGER PRIMARY KEY)")
        conn.execute("INSERT INTO fetch_tokens_migrated VALUES (1)")
        conn.commit()
        _vmsg("TOKEN MIGRATION: migrated %d tokens from XOR→Fernet", len(rows))
    except Exception as e:
        app.logger.warning("Token migration failed: %s", e)

def _xor_obfuscate(text, key):
    """Legacy XOR obfuscation (used only for one-time migration)."""
    if not text or not key:
        return text
    result = []
    for i, ch in enumerate(text):
        result.append(chr(ord(ch) ^ ord(key[i % len(key)])))
    return "".join(result)

def _save_project(pid, proj, uk=None):
    """Persist project to SQLite. If uk (user_key) is not provided,
    derives it from the current request context (will fail in background threads)."""
    try:
        if uk is None:
            uk = _user_key()
        conn = _db_conn()
        safe = {k: v for k, v in proj.items() if k not in ("_G", "graph_html_path", "_fetch_token")}
        safe["_has_graphify"] = bool(proj.get("graphify_data"))
        safe["_has_crg"] = bool(proj.get("crg_db_path"))
        safe["_has_html"] = bool(proj.get("graph_html_path"))
        conn.execute("INSERT OR REPLACE INTO projects(id, user_key, data) VALUES(?, ?, ?)",
                     (pid, uk, json.dumps(safe)))
        conn.commit()
    except Exception as e:
        app.logger.warning("DB save failed: %s", e)

def _load_projects(uk=None):
    """Load projects from SQLite on startup (owned + shared)."""
    if uk is None:
        return
    try:
        _PROJECTS.setdefault(uk, {})
        conn = _db_conn()
        # Owned projects — use _PROJECTS[uk] directly, NOT _projects()
        # (which calls _user_key() and would cause infinite recursion)
        rows = conn.execute("SELECT id, data FROM projects WHERE user_key = ?", (uk,)).fetchall()
        for row in rows:
            data = json.loads(row["data"])
            if row["id"] not in _PROJECTS[uk]:
                _PROJECTS[uk][row["id"]] = data
        # Shared projects (member of but not owner)
        shared_rows = conn.execute(
            "SELECT pm.project_id, p.data FROM project_members pm "
            "JOIN projects p ON pm.project_id = p.id "
            "WHERE pm.user_key = ? AND p.user_key != ?",
            (uk, uk)
        ).fetchall()
        for row in shared_rows:
            data = json.loads(row["data"])
            if row["project_id"] not in _PROJECTS[uk]:
                _PROJECTS[uk][row["project_id"]] = data
                _vmsg("SHARED LOAD user=%s pid=%d", uk, row["project_id"])
    except Exception as e:
        app.logger.warning("DB load failed: %s", e)


def _get_shared_project(pid):
    """Get a project that the current user has access to via share membership.
    Looks in all user_keys' projects if not in own."""
    # Already in current user's projects?
    proj = _projects().get(pid)
    if proj:
        return proj
    # Check if user is a member of this shared project
    try:
        conn = _db_conn()
        uk = _user_key()
        row = conn.execute(
            "SELECT p.data FROM project_members pm "
            "JOIN projects p ON pm.project_id = p.id "
            "WHERE pm.project_id = ? AND pm.user_key = ?",
            (pid, uk)
        ).fetchone()
        if row:
            data = json.loads(row["data"])
            _projects()[pid] = data  # cache it
            return data
    except Exception:
        pass
    return None


def _store_fetch_token(pid, token, uk=None):
    """Store a git access token for sparse-fetch (Fernet-encrypted, per-user)."""
    if not token:
        return
    try:
        if uk is None:
            uk = _user_key()
        encrypted = _encrypt_token(token)
        if not encrypted:
            return
        conn = _db_conn()
        conn.execute(
            "INSERT OR REPLACE INTO fetch_tokens_v2(project_id, user_key, token, created_at) VALUES(?, ?, ?, ?)",
            (pid, uk, encrypted, datetime.now(timezone.utc).isoformat())
        )
        conn.commit()
    except Exception as e:
        app.logger.warning("Failed to store fetch token: %s", e)

def _load_fetch_token(pid, uk=None):
    """Load and decrypt the stored fetch token for a project+user."""
    try:
        if uk is None:
            uk = _user_key()
        conn = _db_conn()
        row = conn.execute("SELECT token FROM fetch_tokens_v2 WHERE project_id=? AND user_key=?", (pid, uk)).fetchone()
        if row and row["token"]:
            return _decrypt_token(row["token"])
    except Exception as e:
        app.logger.warning("Failed to load fetch token: %s", e)
    return None

def _delete_fetch_token(pid, uk=None):
    """Delete fetch token(s) for a project. If uk is given, only that user's token."""
    try:
        conn = _db_conn()
        if uk is None:
            conn.execute("DELETE FROM fetch_tokens_v2 WHERE project_id=?", (pid,))
        else:
            conn.execute("DELETE FROM fetch_tokens_v2 WHERE project_id=? AND user_key=?", (pid, uk))
        conn.commit()
    except Exception:
        pass

_DEFAULT_SECRET_KEY = "intelligraph-dev-key-do-not-use-in-production"
app.secret_key = os.environ.get("SECRET_KEY", _DEFAULT_SECRET_KEY)

# Validate SECRET_KEY when SSO is enforced (production mode)
if REQUIRE_SSO:
    _sk = os.environ.get("SECRET_KEY", "")
    if not _sk or _sk == _DEFAULT_SECRET_KEY:
        print("FATAL: SECRET_KEY must be set when INTELLIGRAPH_REQUIRE_SSO=true", flush=True)
        sys.exit(1)
    if len(_sk) < 32:
        print("FATAL: SECRET_KEY must be at least 32 characters when SSO is enforced", flush=True)
        sys.exit(1)
else:
    _sk = os.environ.get("SECRET_KEY", "")
    if not _sk or _sk == _DEFAULT_SECRET_KEY:
        _sk = secrets.token_hex(32)
        app.secret_key = _sk
        _vmsg("WARNING: SECRET_KEY not set — generated random key. Tokens will not survive restart.")

SSO_ISSUER = os.environ.get("SSO_ISSUER", "") or os.environ.get("OIDC_ISSUER", "")
SSO_CLIENT_ID = os.environ.get("SSO_CLIENT_ID", "") or os.environ.get("OIDC_CLIENT_ID", "")
SSO_CLIENT_SECRET = os.environ.get("SSO_CLIENT_SECRET", "") or os.environ.get("OIDC_CLIENT_SECRET", "")
SSO_CONFIG = {}

# ── Project storage ───────────────────────────────────────────────
# user_key -> {pid: {name, git_url, status, nodes, edges, crg_db_path, graphify_data, sso_token}}
# user_key is session-based: SSO sub or session ID for anonymous users
_PROJECTS = {}  # {user_key: {pid: project_dict}}
_NEXT_PID = {}   # {user_key: next_pid}`


def _user_key():
    """Stable identifier for the current user across the session."""
    # MCP token-authenticated request: use the token's user_key
    mcp_uk = getattr(g, "mcp_user_key", None)
    if not mcp_uk:
        # SSO guard may not have run (REQUIRE_SSO=false) — check token directly
        token = request.headers.get("X-MCP-Token", "").strip() if request else ""
        if token:
            try:
                conn = _db_conn()
                row = conn.execute(
                    "SELECT user_key FROM mcp_tokens WHERE token = ?", (token,)
                ).fetchone()
                if row:
                    mcp_uk = row["user_key"]
                    g.mcp_user_key = mcp_uk
            except Exception:
                pass
    if mcp_uk:
        # Force reload if empty (projects may have been added after first load)
        if mcp_uk not in _PROJECTS or not _PROJECTS.get(mcp_uk):
            _load_projects(mcp_uk)
        return mcp_uk
    # If an MCP token was provided but invalid, don't fall through to "local"
    # — return a throwaway key with no projects
    mcp_token_present = request.headers.get("X-MCP-Token", "").strip() if request else ""
    if mcp_token_present and not mcp_uk:
        return f"_mcp_invalid_{secrets.token_hex(4)}"
    u = get_user()
    if u and u.get("source") == "sso":
        uk = session.get("sso_sub", u["name"])
    elif SSO_ISSUER:
        # SSO configured but not authenticated - keep session-based for multi-user
        uk = session.get("_anon_key") or _init_anon()
    else:
        # No SSO - single-user mode, use stable key so clearing cookies
        # doesn't orphan projects
        uk = "local"
    # Load persisted projects on first access for this user
    if uk not in _PROJECTS:
        _load_projects(uk)
    return uk


def _init_anon():
    key = secrets.token_hex(8)
    session["_anon_key"] = key
    session.permanent = True
    return key


def _projects():
    return _PROJECTS.setdefault(_user_key(), {})


_PID_LOCK = threading.Lock()


def _next_pid():
    """A project id that no user has used before.

    Artifacts, shares, chats and tokens are keyed by the id alone, so ids are unique across users
    and survive a restart: the highest id in memory, in the database and on disk is never reused.
    (Counting from 1 per user made the first clone after a restart overwrite project 1.)"""
    with _PID_LOCK:
        highest = max([_NEXT_PID.get("*", 1) - 1] + [pid for ps in _PROJECTS.values() for pid in ps
                                                     if isinstance(pid, int)])
        try:
            row = _db_conn().execute("SELECT MAX(id) FROM projects").fetchone()
            highest = max(highest, int(row[0] or 0))
        except Exception as e:
            app.logger.warning("could not read the highest project id: %s", e)
        try:
            highest = max([highest] + [int(d) for d in os.listdir(ARTIFACTS_DIR) if d.isdigit()])
        except OSError:
            pass
        _NEXT_PID["*"] = highest + 2
        return highest + 1


def fetch_sso_config():
    global SSO_CONFIG
    if not SSO_ISSUER:
        return
    try:
        url = f"{SSO_ISSUER.rstrip('/')}/.well-known/openid-configuration"
        SSO_CONFIG = requests.get(url, timeout=10, verify=LLM_SSL_VERIFY).json()
    except Exception:
        pass


# ── Auth ─────────────────────────────────────────────────────────

def get_user():
    if "user" in session:
        return session["user"]
    for h in ("X-Auth-Username", "X-Forwarded-User", "X-User", "REMOTE_USER"):
        val = request.headers.get(h)
        if val:
            return {"name": val, "source": "sso-proxy"}
    return None


def _validate_mcp_token(path):
    """Check if the request carries a valid MCP token in the X-MCP-Token header.

    MCP tokens are per-project, stored in the mcp_tokens table.
    Accepted on /api/ endpoints and the snapshot download.
    Returns the project_id if valid, None otherwise.

    Retries with a fresh DB connection if the cached connection is stale
    (e.g. after Docker restart, WAL lock, concurrent write). This fixes
    persistent 401s where the token IS valid but the query fails silently.
    """
    token = request.headers.get("X-MCP-Token", "").strip()
    if not token:
        return None
    for attempt in range(2):
        try:
            conn = _db_conn()
            row = conn.execute(
                "SELECT project_id, user_key FROM mcp_tokens WHERE token = ?", (token,)
            ).fetchone()
            if row:
                g.mcp_user_key = row["user_key"]
                return row["project_id"]
            return None
        except Exception:
            if attempt == 0:
                global _db
                _db = None
            else:
                return None
    return None


@app.before_request
def _sso_guard():
    """Require SSO login for mutating actions when INTELLIGRAPH_REQUIRE_SSO=true."""
    if not REQUIRE_SSO:
        return None
    if not SSO_ISSUER:
        return None  # SSO not configured, can't enforce
    if request.method not in _SSO_PROTECTED_METHODS:
        return None  # read-only methods allowed
    path = request.path
    # Check if this path is open (no auth needed)
    for prefix in _SSO_OPEN_PREFIXES:
        if path.startswith(prefix.replace("<int:pid>", "").replace("<pid>", "")):
            return None
    # /api/ endpoints: allow with valid MCP token (X-MCP-Token header)
    if path.startswith("/api/"):
        pid = _validate_mcp_token(path)
        if pid is not None:
            return None  # valid MCP token — allow
        # No valid MCP token — fall through to SSO check
    # Mutating route — require SSO auth
    u = get_user()
    if not u:
        if request.path.startswith("/api/"):
            return jsonify({"error": "login_required", "message": "SSO login required for this action.",
                            "login_url": "/auth/login"}), 401
        return jsonify({"error": "login_required", "message": "SSO login required for this action.",
                        "login_url": "/auth/login"}), 401
    return None


@app.route("/auth/login")
def auth_login():
    if not SSO_ISSUER:
        return jsonify({"error": "SSO not configured"}), 400
    if not SSO_CONFIG:
        fetch_sso_config()
    if not SSO_CONFIG:
        return jsonify({"error": "Cannot reach SSO provider. Check that SSO_ISSUER is accessible from the container."}), 503
    state = secrets.token_urlsafe(16)
    session["sso_state"] = state
    params = {
        "client_id": SSO_CLIENT_ID,
        "response_type": "code",
        "scope": "openid profile email",
        "redirect_uri": f"{SITE_URL.rstrip('/')}/auth/callback" if SITE_URL else url_for("auth_callback", _external=True),
        "state": state,
    }
    # PKCE: when no client secret, use code challenge/verifier (RFC 7636)
    if not SSO_CLIENT_SECRET:
        code_verifier = secrets.token_urlsafe(64)
        code_challenge = base64.urlsafe_b64encode(
            hashlib.sha256(code_verifier.encode("ascii")).digest()
        ).rstrip(b"=").decode("ascii")
        session["sso_code_verifier"] = code_verifier
        params["code_challenge"] = code_challenge
        params["code_challenge_method"] = "S256"
    return redirect(f"{SSO_CONFIG['authorization_endpoint']}?{urlencode(params)}")


@app.route("/auth/callback")
def auth_callback():
    if request.args.get("state") != session.pop("sso_state", None):
        return "Invalid state", 400
    try:
        token_data = {
            "grant_type": "authorization_code",
            "code": request.args.get("code"),
            "redirect_uri": f"{SITE_URL.rstrip('/')}/auth/callback" if SITE_URL else url_for("auth_callback", _external=True),
            "client_id": SSO_CLIENT_ID,
        }
        # PKCE: send code_verifier when no client secret; otherwise send secret
        if SSO_CLIENT_SECRET:
            token_data["client_secret"] = SSO_CLIENT_SECRET
        else:
            token_data["code_verifier"] = session.pop("sso_code_verifier", "")
        token_resp = requests.post(SSO_CONFIG["token_endpoint"], data=token_data,
                                   timeout=10, verify=LLM_SSL_VERIFY).json()
        access_token = token_resp.get("access_token")
        if not access_token:
            return f"Token error: {token_resp.get('error_description', 'unknown')}", 400
        userinfo = requests.get(SSO_CONFIG["userinfo_endpoint"],
                                headers={"Authorization": f"Bearer {access_token}"},
                                timeout=10, verify=LLM_SSL_VERIFY).json()
    except requests.exceptions.Timeout:
        return "SSO provider timed out during callback", 504
    except requests.exceptions.ConnectionError:
        return "Cannot reach SSO provider during callback", 502
    except Exception as e:
        return f"SSO callback error: {str(e)[:200]}", 502
    session["user"] = {
        "name": userinfo.get("preferred_username") or userinfo.get("email", "unknown"),
        "email": userinfo.get("email", ""),
        "source": "sso",
    }
    session["sso_access_token"] = access_token
    session["sso_sub"] = userinfo.get("sub", "")
    return redirect("/")


@app.route("/auth/logout")
def auth_logout():
    session.clear()
    if SSO_CONFIG.get("end_session_endpoint"):
        return redirect(SSO_CONFIG["end_session_endpoint"])
    return redirect("/")


@app.route("/auth/me")
def auth_me():
    u = get_user()
    return jsonify({"authenticated": bool(u), "user": u,
                     "sso_configured": bool(SSO_ISSUER),
                     "login_url": "/auth/login" if SSO_ISSUER else None,
                     "logout_url": "/auth/logout"})


# ── LLM relay ────────────────────────────────────────────────────

ALLOWED_LLM_HOSTS = set(h.strip() for h in os.environ.get(
    "LLM_ALLOWED_HOSTS", _DEFAULT_ALLOWED_HOSTS
).split(",") if h.strip())

VIZ_NODE_LIMIT = int(os.environ.get("INTELLIGRAPH_VIZ_NODE_LIMIT", "5000"))

@app.route("/llm/ask", methods=["POST"])
def llm_ask():
    """Relay LLM requests - forwards user's LLM call through the pod."""
    data = request.get_json(force=True)
    llm_url = data.get("url", "").strip().rstrip("/")
    llm_token = data.get("token", "").strip()
    payload = data.get("payload", {})

    if not llm_url:
        return jsonify({"error": "llm_url required"}), 400

    host = urlparse(llm_url).hostname
    if host not in ALLOWED_LLM_HOSTS:
        print(f"[LLM] BLOCKED host={host} allowed={ALLOWED_LLM_HOSTS}", flush=True)
        return jsonify({"error": "provider not allowed"}), 403

    headers = {"Content-Type": "application/json"}
    if llm_token:
        headers["Authorization"] = f"Bearer {llm_token}"

    try:
        print(f"[LLM] -> URL={llm_url}", flush=True)
        print(f"[LLM] -> model={payload.get('model')!r} msgs={len(payload.get('messages', []))} max_tokens={payload.get('max_tokens')} stream={'stream' in payload} temp={payload.get('temperature')}", flush=True)
        print(f"[LLM] -> payload_json={json.dumps(payload)[:800]}", flush=True)
        resp = requests.post(llm_url, json=payload, headers=headers, timeout=int(os.environ.get("INTELLIGRAPH_LLM_TIMEOUT", "120")), verify=LLM_SSL_VERIFY)
        resp.encoding = "utf-8"
        print(f"[LLM] <- status={resp.status_code} ct={resp.headers.get('content-type','')} body={resp.text[:500]}", flush=True)
        return jsonify({"status": resp.status_code, "body": resp.text})
    except requests.exceptions.Timeout:
        return jsonify({"error": "LLM request timed out"}), 504
    except requests.exceptions.ConnectionError as e:
        print(f"[LLM] CONN_ERR {str(e)[:300]}", flush=True)
        return jsonify({"error": "Cannot reach LLM provider"}), 503
    except Exception as e:
        print(f"[LLM] ERROR {str(e)[:500]}", flush=True)
        return jsonify({"error": str(e)}), 502


@app.route("/llm/models", methods=["POST"])
def llm_models():
    """Fetch available models from provider."""
    data = request.get_json(force=True)
    llm_url = data.get("url", "").strip()
    llm_token = data.get("token", "").strip()
    if not llm_url:
        return jsonify({"models": []})
    base = re.sub(r"/chat/completions/?$", "", llm_url.rstrip("/"))
    models_url = f"{base}/models"
    host = urlparse(base).hostname
    if host not in ALLOWED_LLM_HOSTS:
        return jsonify({"models": []})
    headers = {}
    if llm_token:
        headers["Authorization"] = f"Bearer {llm_token}"
    try:
        resp = requests.get(models_url, headers=headers, timeout=15, verify=LLM_SSL_VERIFY)
        if resp.status_code != 200:
            return jsonify({"models": []})
        raw = resp.json()
        items = []
        if isinstance(raw, list):
            items = raw
        elif isinstance(raw, dict):
            items = raw.get("data") or raw.get("models") or raw.get("items") or []
        if not isinstance(items, list):
            items = [raw] if isinstance(raw, dict) else []
        models = []
        for item in items:
            if not isinstance(item, dict):
                continue
            mid = item.get("id") or item.get("name") or item.get("slug") or item.get("model") or str(item)
            mname = item.get("name") or item.get("id") or item.get("label") or item.get("description") or mid
            context_len = item.get("context_length") or item.get("max_tokens") or item.get("max_context_length") or 0
            pricing = item.get("pricing", {})
            prompt_price = pricing.get("prompt") if isinstance(pricing, dict) else None
            models.append({"id": mid, "name": mname, "context_length": context_len})
        return jsonify({"models": models[:500]})
    except Exception:
        return jsonify({"models": []})


# ── Intent classification ────────────────────────────────────────

# ── Intent classification REMOVED - client-side only via intentDetector.js ──

# ── Downloads ────────────────────────────────────────────────────

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_QUICKSTART = """Intelligraph - local code index and MCP server
==============================================

Needs Python 3.10+ and nothing else.

1. Unzip this archive somewhere permanent, e.g. ~/tools/intelligraph
2. In the repository you work on, run:
       python /path/to/intelligraph/run.py init
   It prints the MCP server entry to paste into opencode.json
   (or .mcp.json for Claude Code) and writes .intelligraph.json.
3. Optional - connect more repositories: list them under "repos" in
   .intelligraph.json, or download one this pod has built with:
       python /path/to/intelligraph/run.py sync --pod <pod url> --project <id> --token <mcp token>

The agent then has five tools: find, show, usages, map, trace.
From a terminal the same tools are commands: run.py find <name>, run.py usages <name>, ...
"""


def _package_zip():
    import io, zipfile
    buf = io.BytesIO()
    pkg = os.path.join(_REPO_ROOT, "intelligraph")
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name in sorted(os.listdir(pkg)):
            if name.endswith(".py"):
                zf.write(os.path.join(pkg, name), f"intelligraph/intelligraph/{name}")
        zf.write(os.path.join(_REPO_ROOT, "run.py"), "intelligraph/run.py")
        zf.writestr("intelligraph/README.txt", _QUICKSTART)
        agents = os.path.join(_REPO_ROOT, "AGENTS.md")
        if os.path.isfile(agents):
            zf.write(agents, "intelligraph/AGENTS.md")
    buf.seek(0)
    return buf


@app.route("/download/intelligraph")
@app.route("/download/intelligraph-mcp")
@app.route("/download/mcp-server")
def download_intelligraph():
    """The local tool (CLI + MCP server) as a zip: pure Python, no dependencies."""
    return send_file(_package_zip(), as_attachment=True, download_name="intelligraph.zip",
                     mimetype="application/zip")


@app.route("/download/agent")
def download_agent():
    """The short agent note (AGENTS.md) that tells a coding agent about the tools."""
    return send_file(os.path.join(_REPO_ROOT, "AGENTS.md"), as_attachment=True,
                     download_name="AGENTS.md", mimetype="text/markdown")


@app.route("/projects/<int:pid>/sync")
def project_sync(pid):
    """Download graph.db + graph.json + metadata as a zip for local MCP sync.

    Auth handled by _sso_guard:
    - SSO off: no auth needed
    - SSO on: MCP token via X-MCP-Token header
    """
    proj = _projects().get(pid) or _get_shared_project(pid)
    if not proj:
        return jsonify({"error": "project not found"}), 404

    crg_path = proj.get("crg_db_path")
    gf_path = proj.get("graphify_path")
    import ig_bridge
    ig_path = ig_bridge.resolve_index_path(pid, proj, ARTIFACTS_DIR)
    has_crg = bool(crg_path and os.path.isfile(crg_path))
    has_index = os.path.isfile(ig_path)

    if not has_crg and not has_index:
        return jsonify({"error": "nothing to sync yet - the project has not finished building"}), 404

    # Build zip in memory
    import io
    import zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        if has_index:
            with tempfile.TemporaryDirectory() as tmp:
                zf.write(ig_bridge.consistent_copy(ig_path, os.path.join(tmp, "intelligraph.db")), "intelligraph.db")
        if has_crg:
            zf.write(crg_path, "graph.db")
        if gf_path and os.path.isfile(gf_path):
            zf.write(gf_path, "graph.json")
        meta = {
            "project_id": pid,
            "project_name": proj.get("name", ""),
            "nodes": proj.get("nodes", 0),
            "edges": proj.get("edges", 0),
            "original_repo_dir": proj.get("original_repo_dir", ""),
            "nm_index_available": bool(proj.get("nm_index_path") and os.path.isfile(proj.get("nm_index_path", ""))),
            "synced_at": datetime.now(timezone.utc).isoformat(),
        }
        zf.writestr("metadata.json", json.dumps(meta, indent=2))
        # Include node_modules index if available
        nm_path = proj.get("nm_index_path")
        if nm_path and os.path.isfile(nm_path):
            zf.write(nm_path, "nm_index.db")
            _vmsg("SYNC pid=%d - nm_index.db included (%d bytes)", pid, os.path.getsize(nm_path))
        else:
            _vmsg("SYNC pid=%d - WARNING: nm_index.db not available (package() symbol offsets will use file scan fallback)", pid)
    buf.seek(0)

    _vmsg("SYNC pid=%d - sending zip (graph.db=%s, graph.json=%s)", pid,
          os.path.getsize(crg_path) if has_crg else 0,
          os.path.getsize(gf_path) if gf_path and os.path.isfile(gf_path) else 0)
    return send_file(buf, as_attachment=True,
                     download_name=f"intelligraph-sync-{pid}.zip",
                     mimetype="application/zip")


@app.route("/projects/<int:pid>/mcp-update", methods=["POST"])
def project_mcp_update(pid):
    """Check if graph data has been updated since last sync.

    Returns last_modified timestamp and sync URL.
    The local MCP calls this to decide if re-sync is needed.
    """
    proj = _projects().get(pid) or _get_shared_project(pid)
    if not proj:
        return jsonify({"error": "project not found"}), 404

    mcp_pid = _validate_mcp_token(request.path)
    if mcp_pid != pid:
        return jsonify({"error": "unauthorized"}), 401

    crg_path = proj.get("crg_db_path")
    last_modified = None
    if crg_path and os.path.isfile(crg_path):
        last_modified = datetime.fromtimestamp(
            os.path.getmtime(crg_path), tz=timezone.utc
        ).isoformat()

    return jsonify({
        "project_id": pid,
        "sync_url": f"/projects/{pid}/sync",
        "last_modified": last_modified,
        "nodes": proj.get("nodes", 0),
        "edges": proj.get("edges", 0),
    })





# ── Project management ───────────────────────────────────────────

def _name_from_url(url):
    # Bitbucket Server: .../projects/KEY/repos/NAME[/browse]
    m = re.search(r"/repos/([^/]+)", url)
    if m:
        return m.group(1)
    # Bitbucket Cloud / generic: last path segment
    m = re.search(r"/([^/]+?)(?:\.git)?$", url.rstrip("/"))
    return m.group(1) if m else url


@app.route("/projects", methods=["GET"])
def list_projects():
    return jsonify([{**_project_summary(pid, p), "git_url": p.get("git_url", ""),
                     "original_repo_dir": p.get("original_repo_dir", "")}
                    for pid, p in _projects().items()])


# ── Git helpers ────────────────────────────────────────────────────

def _git_auth_args(access_token=None):
    """Build git -c arguments for SSL + Bearer auth, matching manual working command.

    Returns list like:
      ["-c", "http.sslVerify=false", "-c", "http.extraHeader=Authorization: Bearer <token>"]
    """
    args = ["-c", f"http.sslVerify={'true' if GIT_SSL_VERIFY else 'false'}"]
    if access_token:
        args += ["-c", f"http.extraHeader=Authorization: Bearer {access_token}"]
    return args


def _git_env():
    """Minimal git env - no token in here, just suppress interactive prompts."""
    return {**os.environ, "GIT_TERMINAL_PROMPT": "0"}


_BRANCH_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._/\-]{0,199}$")


def _valid_branch(name):
    """A branch name that is safe to hand to git as an argument (it can never be read as an option)."""
    return bool(name) and bool(_BRANCH_RE.match(name)) and ".." not in name and not name.endswith(("/", ".lock"))


def _record_revision(proj, repo_dir, keep_branch=False):
    """Remember which branch and commit the project's graphs and index are built from.

    keep_branch: the caller already set proj["branch"] (after a fetch + reset the local HEAD
    still carries the name of the branch that was cloned first, so it cannot be trusted)."""
    try:
        import ig_bridge                    # puts the repository root on sys.path
        head = ig_bridge.git_head(repo_dir)
        if not head:
            return
        if head.get("branch") and not (keep_branch and proj.get("branch")):
            proj["branch"] = head["branch"]
        proj["commit"] = head.get("commit", "")
        r = subprocess.run(["git", "log", "-1", "--format=%cI%x09%s"], capture_output=True, text=True,
                           timeout=10, cwd=repo_dir, env=_git_env())
        if r.returncode == 0 and "\t" in r.stdout:
            date, subject = r.stdout.strip().split("\t", 1)
            proj["commit_date"], proj["commit_subject"] = date, subject[:200]
        proj["built_at"] = datetime.now(timezone.utc).isoformat()
    except Exception as e:
        app.logger.warning("could not record revision: %s", e)


def _project_summary(pid, p):
    """What the UI needs to list a project."""
    return {"id": pid, "name": p.get("name"), "status": p.get("status"),
            "nodes": p.get("nodes", 0), "edges": p.get("edges", 0),
            "has_graphify": bool(p.get("graphify_data")),
            "has_crg": bool(p.get("crg_db_path") and os.path.exists(p.get("crg_db_path", ""))),
            "workspace_type": p.get("workspace_type", "standard"),
            "branch": p.get("branch", ""), "commit": p.get("commit", ""),
            "commit_date": p.get("commit_date", ""), "commit_subject": p.get("commit_subject", ""),
            "built_at": p.get("built_at", "")}


def redact_secret(text, token=None):
    """Replace token or BBDC- patterns with [REDACTED]."""
    import re as _re
    result = text
    if token and token in result:
        result = result.replace(token, "[REDACTED]")
    result = _re.sub(r"BBDC-[A-Za-z0-9+/=_-]+", "[REDACTED]", result)
    result = _re.sub(r"Authorization: Bearer\s+\S+", "Authorization: Bearer [REDACTED]", result)
    return result


def _clean_remote_url(repo_dir):
    """Ensure no token leaked into git remote origin URL."""
    try:
        r = subprocess.run(
            ["git", "remote", "get-url", "origin"],
            cwd=repo_dir, capture_output=True, text=True, timeout=10, env=_git_env(),
        )
        if r.returncode == 0:
            url = r.stdout.strip()
            if "BBDC-" in url or "x-token-auth:" in url or "://" in url and "@" in url.split("://", 1)[-1]:
                cleaned = url.split("://", 1)[0] + "://" + url.split("://", 1)[-1].split("@", 1)[-1]
                subprocess.run(
                    ["git", "remote", "set-url", "origin", cleaned],
                    cwd=repo_dir, capture_output=True, timeout=10, env=_git_env(),
                )
                app.logger.warning("Cleaned embedded credentials from remote origin in %s", repo_dir)
    except Exception:
        pass  # non-fatal

@app.route("/projects/clone", methods=["POST"])
def clone_project():
    try:
        data = request.get_json(force=True)
        git_url = data.get("git_url", "").strip()
        clone_type = data.get("type", "bitbucket")
        access_token = data.get("access_token")
        if access_token is not None:
            access_token = access_token.strip() or None
        name = data.get("name") or _name_from_url(git_url)
        clone_branch = (data.get("branch") or "").strip()
        if clone_branch and not _valid_branch(clone_branch):
            return jsonify({"error": "invalid_branch", "message": "That is not a valid branch name."}), 400
        pid = _next_pid()
        proj = {"name": name, "git_url": git_url, "status": "cloning", "nodes": 0, "edges": 0}

        _vmsg("CLONE START pid=%d name=%s url=%s type=%s", pid, name, git_url, clone_type)

        if not git_url and clone_type != "upload":
            return jsonify({"error": "git_url required (GitHub or Bitbucket)"}), 400

        if clone_type == "upload" or (not git_url and clone_type == "upload"):
            proj["status"] = "pending_upload"
            _projects()[pid] = proj
            _save_project(pid, proj)
            _vmsg("CLONE UPLOAD pid=%d - waiting for file upload", pid)

        if clone_type in ("bitbucket", "git") and git_url:
            proj["status"] = "cloning"
            proj["crg_nodes"] = 0
            _projects()[pid] = proj
            repo_dir = os.path.join(REPO_DIR, f"{_user_key()}-{pid}-{uuid.uuid4().hex[:12]}")
            os.makedirs(repo_dir)

            auth_mode = data.get("auth_mode")
            use_bearer = auth_mode == "bitbucket_datacenter_bearer"

            if use_bearer and access_token is None:
                _vmsg("CLONE FAIL pid=%d - bearer mode but no token", pid)
                return jsonify({"error": "missing_repo_credentials", "message": "Provide a Bitbucket Data Center HTTP access token for Bearer auth."}), 400

            # ── Dry-run: return redacted command shape, no git calls ──
            if data.get("dry_run"):
                _vmsg("CLONE DRY-RUN pid=%d - returning command shape only", pid)
                _projects().pop(pid, None)
                redacted_token = access_token if (use_bearer and access_token) else None
                git_auth = _git_auth_args(access_token=redacted_token)
                def _redact_cmd(cmd_list):
                    return [redact_secret(c, redacted_token) for c in cmd_list]
                preflight_cmd = _redact_cmd(["git"] + git_auth + ["ls-remote", git_url])
                clone_cmd = _redact_cmd(["git"] + git_auth + ["clone", "--depth", "1", git_url, "<repo_dir>"])
                result = {
                    "ok": True, "dry_run": True,
                    "git_url": git_url,
                    "auth_mode": auth_mode or None,
                    "token_present": access_token is not None,
                    "token_prefix": access_token[:5] + "..." if access_token else None,
                    "token_length": len(access_token) if access_token else 0,
                    "preflight_cmd_redacted": preflight_cmd,
                    "clone_cmd_redacted": clone_cmd,
                    "git_terminal_prompt": "0",
                }
                return jsonify(result)

            # ── Auth mode ──
            _vmsg("CLONE AUTH pid=%d - use_bearer=%s", pid, use_bearer)
            proj["auth_mode"] = auth_mode or ""
            git_auth = _git_auth_args(access_token=access_token if use_bearer else None)
            git_env = _git_env()

            # Clone URL stays clean - token goes in http.extraHeader, not the URL
            clone_url = git_url
            if not use_bearer and "bitbucket" in git_url.lower():
                use_token = access_token or session.get("sso_access_token", "")
                if use_token:
                    try:
                        host = git_url.split("://", 1)[-1].split("/", 1)[0]
                        path = git_url.split("://", 1)[-1].split("/", 1)[1]
                        clone_url = f"https://x-token-auth:{use_token}@{host}/{path}"
                    except (ValueError, IndexError):
                        app.logger.warning("Could not parse git URL for token embedding")

            # ── Preflight: ls-remote ──
            _vmsg("CLONE PREFLIGHT pid=%d - git ls-remote %s", pid, git_url)
            r = subprocess.run(["git"] + git_auth + ["ls-remote", clone_url],
                             capture_output=True, text=True, timeout=30, env=git_env)
            if r.returncode != 0:
                _vmsg("CLONE PREFLIGHT FAIL pid=%d - rc=%d stderr=%s", pid, r.returncode, (r.stderr or "")[:200])
                _projects().pop(pid, None)
                _rmtree_hard(repo_dir)
                err = (r.stderr or "").lower()
                if use_bearer and ("401" in err or "403" in err or "authentication" in err or "access denied" in err or "could not read" in err):
                    return jsonify({"error": "bitbucket_auth_failed", "message": "Bitbucket rejected the Bearer token. Check repo read permission."}), 401
                if "not found" in err or "could not read" in err:
                    return jsonify({"error": "repo_not_found_or_no_access", "message": "Repository was not found or the token does not have access."}), 500
                if "certificate" in err or "tls" in err or "ssl" in err or "verify" in err:
                    return jsonify({"error": "git_tls_ca_untrusted", "message": "Git SSL certificate verification error (http.sslVerify=false is set). The Bitbucket server SSL certificate may be misconfigured. Contact your infrastructure team."}), 500
                return jsonify({"error": "clone_failed", "message": redact_secret(r.stderr[:500], access_token)}), 500
            _vmsg("CLONE PREFLIGHT OK pid=%d", pid)

            # ── Clone ──
            _vmsg("CLONE GIT pid=%d - git clone --depth 1 %s", pid, git_url)
            proj["status"] = "building"
            r = subprocess.run(["git"] + git_auth + ["clone", "--depth", "1"]
                               + (["--branch", clone_branch] if clone_branch else []) + [clone_url, repo_dir],
                               capture_output=True, text=True, timeout=120, env=git_env)
            if r.returncode != 0:
                _vmsg("CLONE GIT FAIL pid=%d - rc=%d stderr=%s", pid, r.returncode, (r.stderr or "")[:200])
                _projects().pop(pid, None)
                _rmtree_hard(repo_dir)
                return jsonify({"error": "clone_failed", "message": redact_secret(r.stderr[:500], access_token)}), 500
            _vmsg("CLONE GIT OK pid=%d - repo at %s", pid, repo_dir)

            # Scrub any leaked token from remote origin
            _clean_remote_url(repo_dir)

            # Store fetch token for on-demand sparse fetch (Fernet-encrypted in SQLite)
            fetch_token = access_token or session.get("sso_access_token", "")
            if fetch_token:
                _store_fetch_token(pid, fetch_token, uk=_user_key())
                _vmsg("CLONE TOKEN STORED pid=%d - saved for sparse fetch", pid)

            proj["repo_dir"] = repo_dir
            proj["status"] = "queued"
            _save_project(pid, proj)

            # Capture user_key for worker thread (Flask session not available there)
            uk = _user_key()

            # ── Enqueue build (async via build queue, or sync in TESTING mode) ──
            def _build_job(pid=pid, proj=proj, repo_dir=repo_dir, uk=uk):
                try:
                    _vmsg("BUILD START pid=%d - graphify + CRG", pid)
                    _record_revision(proj, repo_dir)
                    _build_graphs(pid, proj, repo_dir, user_key=uk)
                    proj["status"] = "ready"
                    _save_project(pid, proj, uk=uk)
                    _vmsg("BUILD DONE pid=%d - status=ready nodes=%s edges=%s", pid, proj.get("nodes", 0), proj.get("edges", 0))
                except Exception as e:
                    proj["status"] = "error"
                    proj["build_error"] = str(e)[:500]
                    _save_project(pid, proj, uk=uk)
                    _vmsg("BUILD FAILED pid=%d - %s", pid, str(e)[:300])
                    print(f"[BUILD ERROR] pid={pid}: {e}", file=sys.stderr, flush=True)

            if app.config.get("TESTING"):
                _build_job()
            else:
                from build_queue import build_queue
                build_queue.submit(_build_job)
                _vmsg("BUILD QUEUED pid=%d - enqueued to build_queue", pid)

            # Return immediately - frontend polls /status until ready
            return jsonify(_project_summary(pid, proj))

        _projects()[pid] = proj
        # Return lightweight response - graph data is fetched separately via /graph-data
        return jsonify(_project_summary(pid, proj))

    except Exception as e:
        import traceback
        app.logger.warning("Clone error [%s]: %s\n%s", _user_key(), str(e)[:500], traceback.format_exc())
        return jsonify({"error": redact_secret(str(e)[:500], access_token if 'access_token' in locals() else None)}), 500


def _tail_log(path, lines=5):
    """Read the last N lines of a log file (for error reporting)."""
    try:
        with open(path, "r", errors="replace") as f:
            all_lines = f.readlines()
            return "".join(all_lines[-lines:])[:500]
    except Exception:
        return "(log unavailable)"


def _build_nm_index(repo_dir, index_path):
    """Scan node_modules/**/*.d.ts and build a SQLite index of exported symbols.

    Indexes: class, enum, type, const, function, interface, declare statements.
    Returns the path to nm_index.db.
    """
    import re, sqlite3, glob

    nm_dir = os.path.join(repo_dir, "node_modules")
    if not os.path.isdir(nm_dir):
        _vmsg("NM INDEX - no node_modules dir, skipping")
        return

    # Symbol patterns: export class X, export declare enum X, declare class X, etc.
    patterns = [
        re.compile(r'^\s*export\s+(?:default\s+)?(?:declare\s+)?(?:abstract\s+)?(class|enum|interface|type|const|function)\s+(\w+)', re.MULTILINE),
        re.compile(r'^\s*declare\s+(?:abstract\s+)?(class|enum|interface|type|const|function)\s+(\w+)', re.MULTILINE),
        re.compile(r'^\s*export\s+\{[^}]*\s+(\w+)\s*(?:as\s+\w+)?\s*\}', re.MULTILINE),
    ]

    conn = sqlite3.connect(index_path)
    conn.execute("DROP TABLE IF EXISTS nm_symbols")
    conn.execute("""CREATE TABLE nm_symbols (
        name TEXT, kind TEXT, file_path TEXT,
        line_start INTEGER, line_end INTEGER,
        signature TEXT, package_name TEXT
    )""")
    conn.execute("CREATE INDEX idx_nm_name ON nm_symbols(LOWER(name))")

    dts_files = glob.glob(os.path.join(nm_dir, "**", "*.d.ts"), recursive=True)
    total_symbols = 0

    for dts_path in dts_files:
        try:
            with open(dts_path, "r", encoding="utf-8", errors="replace") as f:
                content = f.read()
        except Exception:
            continue

        rel_path = os.path.relpath(dts_path, repo_dir).replace("\\", "/")

        # Derive package name from path: node_modules/@scope/name/dist/index.d.ts -> @scope/name
        parts = rel_path.split("/")
        if len(parts) >= 3 and parts[0] == "node_modules":
            if parts[1].startswith("@"):
                pkg_name = "/".join(parts[1:3]) if len(parts) >= 3 else parts[1]
            else:
                pkg_name = parts[1]
        else:
            pkg_name = parts[-2] if len(parts) >= 2 else "unknown"

        lines = content.split("\n")

        for pat in patterns:
            for m in pat.finditer(content):
                groups = m.groups()
                if len(groups) >= 2 and groups[-2]:
                    kind = groups[-2]
                    name = groups[-1]
                elif len(groups) >= 1 and groups[0]:
                    kind = "export"
                    name = groups[0]
                else:
                    continue

                if not name or len(name) < 2:
                    continue

                line_start = content[:m.start()].count("\n") + 1
                # Estimate line_end: find closing brace or next export
                line_end = line_start
                for i in range(line_start, min(line_start + 50, len(lines))):
                    if i < len(lines) and lines[i].strip().endswith("}"):
                        line_end = i + 1
                        break
                if line_end == line_start:
                    line_end = line_start + 1

                signature = lines[line_start - 1].strip()[:200] if line_start <= len(lines) else ""

                conn.execute(
                    "INSERT INTO nm_symbols (name, kind, file_path, line_start, line_end, signature, package_name) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (name, kind, rel_path, line_start, line_end, signature, pkg_name)
                )
                total_symbols += 1

    conn.commit()
    conn.close()
    _vmsg("NM INDEX - %d symbols from %d .d.ts files", total_symbols, len(dts_files))


def _post_process_ts_symbols(conn, repo_dir, pid):
    """Add TypeScript symbols missed by CRG builder: type aliases, interfaces,
    enums, const object literals, const arrays. Creates REFERENCES edges for
    type-position usage so impact() can trace type-level dependencies.

    CRG builder only indexes File/Class/Function/Test for TypeScript. This
    fills the gap by scanning source files for additional symbol types.
    """
    import re as _re
    import time as _time
    import os as _os
    import bisect as _bisect

    _TS_EXTS = ('.ts', '.tsx')
    _SKIP_DIRS = frozenset({
        'node_modules', '.git', 'dist', 'build', 'out',
        '.code-review-graph', '.nuxt', '.cache', '.vite',
        'webpack', '__generated__', 'generated', 'codegen',
    })

    _TYPE_ALIAS_RE = _re.compile(
        r'^[ \t]*(?:export\s+)?type\s+(\w+)\s*=\s*(.+?)(?:;|\n|$)', _re.MULTILINE)
    _INTERFACE_RE = _re.compile(
        r'^[ \t]*(?:export\s+)?interface\s+(\w+)', _re.MULTILINE)
    _ENUM_RE = _re.compile(
        r'^[ \t]*(?:export\s+)?(?:const\s+)?enum\s+(\w+)', _re.MULTILINE)
    _CONST_RECORD_RE = _re.compile(
        r'^[ \t]*(?:export\s+)?const\s+(\w+)\s*:\s*Record\s*<\s*(\w+)', _re.MULTILINE)
    _CONST_TYPED_OBJ_RE = _re.compile(
        r'^[ \t]*(?:export\s+)?const\s+(\w+)\s*:\s*([A-Z]\w+)\s*=\s*\{', _re.MULTILINE)
    _CONST_ARRAY_RE = _re.compile(
        r'^[ \t]*(?:export\s+)?const\s+(\w+)\s*=\s*\[', _re.MULTILINE)
    _TYPE_NAME_RE = _re.compile(r'\b([A-Z]\w+)\b')

    _BUILTIN_TYPES = frozenset({
        "Array", "Record", "Partial", "Pick", "Omit", "Readonly",
        "Promise", "Map", "Set", "WeakMap", "WeakSet", "Function",
        "Object", "String", "Number", "Boolean", "Symbol", "BigInt",
        "Date", "RegExp", "Error", "JSON", "Math", "Console",
    })

    ts_files = []
    for root, dirs, files in _os.walk(repo_dir):
        dirs[:] = [d for d in dirs if d not in _SKIP_DIRS]
        for f in files:
            if f.endswith(_TS_EXTS) and not f.endswith('.d.ts'):
                ts_files.append(_os.path.join(root, f))

    if not ts_files:
        return

    _vmsg("POST-PROCESS TS pid=%d - scanning %d .ts/.tsx files", pid, len(ts_files))

    new_symbols = []
    type_refs = []

    for full_path in ts_files:
        try:
            with open(full_path, "r", errors="replace") as f:
                content = f.read()
        except Exception:
            continue

        rel_path = full_path.replace("\\", "/")
        if repo_dir:
            repo_norm = repo_dir.replace("\\", "/")
            if rel_path.startswith(repo_norm + "/"):
                rel_path = rel_path[len(repo_norm) + 1:]
            elif rel_path.startswith(repo_norm):
                rel_path = rel_path[len(repo_norm):].lstrip("/")

        lines = content.split('\n')
        line_starts = [0]
        for i, c in enumerate(content):
            if c == '\n':
                line_starts.append(i + 1)

        def _line_num(pos):
            return _bisect.bisect_right(line_starts, pos)

        def _find_end(start_line, max_lines=60):
            depth = 0
            started = False
            for i in range(start_line - 1, min(start_line + max_lines, len(lines))):
                ln = lines[i]
                depth += ln.count('{') + ln.count('[') - ln.count('}') - ln.count(']')
                if '{' in ln or '[' in ln:
                    started = True
                if started and depth <= 0:
                    return i + 1
                if not started and ';' in ln:
                    return i + 1
            return min(start_line + 20, len(lines))

        seen_in_file = set()

        for m in _TYPE_ALIAS_RE.finditer(content):
            name = m.group(1)
            if (name, rel_path) in seen_in_file:
                continue
            seen_in_file.add((name, rel_path))
            line_start = _line_num(m.start())
            line_end = _find_end(line_start)
            new_symbols.append((name, "Type", rel_path, line_start, line_end))
            rhs = "".join(lines[line_start - 1:line_end])
            for ref_m in _TYPE_NAME_RE.finditer(rhs):
                ref = ref_m.group(1)
                if ref != name and ref not in _BUILTIN_TYPES:
                    type_refs.append((name, f"{rel_path}::{name}", ref, rel_path, line_start))

        for m in _INTERFACE_RE.finditer(content):
            name = m.group(1)
            if (name, rel_path) in seen_in_file:
                continue
            seen_in_file.add((name, rel_path))
            line_start = _line_num(m.start())
            line_end = _find_end(line_start)
            new_symbols.append((name, "Type", rel_path, line_start, line_end))

        for m in _ENUM_RE.finditer(content):
            name = m.group(1)
            if (name, rel_path) in seen_in_file:
                continue
            seen_in_file.add((name, rel_path))
            line_start = _line_num(m.start())
            line_end = _find_end(line_start)
            new_symbols.append((name, "Type", rel_path, line_start, line_end))

        for m in _CONST_RECORD_RE.finditer(content):
            name = m.group(1)
            type_ref = m.group(2)
            if (name, rel_path) in seen_in_file:
                continue
            seen_in_file.add((name, rel_path))
            line_start = _line_num(m.start())
            line_end = _find_end(line_start)
            new_symbols.append((name, "Variable", rel_path, line_start, line_end))
            type_refs.append((name, f"{rel_path}::{name}", type_ref, rel_path, line_start))

        for m in _CONST_TYPED_OBJ_RE.finditer(content):
            name = m.group(1)
            type_ref = m.group(2)
            if (name, rel_path) in seen_in_file:
                continue
            seen_in_file.add((name, rel_path))
            line_start = _line_num(m.start())
            line_end = _find_end(line_start)
            new_symbols.append((name, "Variable", rel_path, line_start, line_end))
            if type_ref not in _BUILTIN_TYPES:
                type_refs.append((name, f"{rel_path}::{name}", type_ref, rel_path, line_start))

        for m in _CONST_ARRAY_RE.finditer(content):
            name = m.group(1)
            if (name, rel_path) in seen_in_file:
                continue
            seen_in_file.add((name, rel_path))
            line_start = _line_num(m.start())
            line_end = _find_end(line_start)
            new_symbols.append((name, "Variable", rel_path, line_start, line_end))

    if not new_symbols:
        _vmsg("POST-PROCESS TS pid=%d - no new symbols found", pid)
        return

    now = _time.time()
    inserted = 0
    for name, kind, rel_path, line_start, line_end in new_symbols:
        existing = conn.execute(
            "SELECT 1 FROM nodes WHERE LOWER(name) = LOWER(?) AND file_path = ? LIMIT 1",
            (name, rel_path)
        ).fetchone()
        if existing:
            continue
        qname = f"{rel_path}::{name}"
        try:
            conn.execute(
                "INSERT OR IGNORE INTO nodes "
                "(kind, name, qualified_name, file_path, line_start, line_end, "
                "language, parent_name, params, return_type, modifiers, is_test, "
                "file_hash, extra, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, 'typescript', NULL, NULL, NULL, NULL, 0, NULL, '{}', ?)",
                (kind, name, qname, rel_path, line_start, line_end, now)
            )
            inserted += 1
        except Exception:
            pass

    if inserted > 0:
        try:
            conn.execute("INSERT INTO nodes_fts(nodes_fts) VALUES('rebuild')")
        except Exception:
            pass

    name_to_qnames = {}
    for row in conn.execute(
        "SELECT name, qualified_name FROM nodes WHERE name IS NOT NULL"
    ).fetchall():
        key = (row[0] or "").lower()
        if key not in name_to_qnames:
            name_to_qnames[key] = []
        name_to_qnames[key].append(row[1])

    # Build set of post-processed type names for signature scanning
    pp_type_names = set()
    for name, kind, rel_path, line_start, line_end in new_symbols:
        if kind in ("Type", "Variable"):
            pp_type_names.add(name.lower())
    pp_type_names = sorted(pp_type_names)

    # Scan CRG-built function/class signatures for references to post-processed types.
    # CRG doesn't create REFERENCES edges for type annotations — this connects
    # functions that use a type in their params/return type to that type node.
    sig_edges = 0
    if pp_type_names:
        try:
            sig_rows = conn.execute(
                "SELECT name, qualified_name, file_path, signature, return_type, line_start "
                "FROM nodes WHERE kind IN ('Function', 'Class', 'Test') "
                "AND signature IS NOT NULL"
            ).fetchall()
            for sr in sig_rows:
                sig_text = (sr[3] or "") + " " + (sr[4] or "")
                if not sig_text.strip():
                    continue
                sig_lower = sig_text.lower()
                for tn in pp_type_names:
                    if tn in sig_lower:
                        source_qname = sr[1]
                        target_qnames = name_to_qnames.get(tn, [])
                        for tq in target_qnames[:3]:
                            existing_edge = conn.execute(
                                "SELECT 1 FROM edges WHERE source_qualified = ? "
                                "AND target_qualified = ? AND kind = 'REFERENCES' LIMIT 1",
                                (source_qname, tq)
                            ).fetchone()
                            if not existing_edge:
                                try:
                                    conn.execute(
                                        "INSERT INTO edges "
                                        "(source_qualified, target_qualified, kind, "
                                        "file_path, line, extra, confidence, "
                                        "confidence_tier, updated_at) "
                                        "VALUES (?, ?, 'REFERENCES', ?, ?, '{}', 1.0, 'high', ?)",
                                        (source_qname, tq, sr[2], sr[5] or 0, now)
                                    )
                                    sig_edges += 1
                                except Exception:
                                    pass
        except Exception as e:
            _vmsg("POST-PROCESS TS pid=%d - signature scan failed: %s", pid, str(e)[:200])

    edges_inserted = 0
    for source_name, source_qname, target_name, file_path, line_num in type_refs:
        target_qnames = name_to_qnames.get(target_name.lower(), [])
        if not target_qnames:
            continue
        for target_qname in target_qnames[:3]:
            existing_edge = conn.execute(
                "SELECT 1 FROM edges WHERE source_qualified = ? AND target_qualified = ? AND kind = 'REFERENCES' LIMIT 1",
                (source_qname, target_qname)
            ).fetchone()
            if existing_edge:
                continue
            try:
                conn.execute(
                    "INSERT INTO edges "
                    "(source_qualified, target_qualified, kind, file_path, line, "
                    "extra, confidence, confidence_tier, updated_at) "
                    "VALUES (?, ?, 'REFERENCES', ?, ?, '{}', 1.0, 'high', ?)",
                    (source_qname, target_qname, file_path, line_num, now)
                )
                edges_inserted += 1
            except Exception:
                pass

    conn.commit()
    _vmsg("POST-PROCESS TS pid=%d - %d nodes, %d edges, %d sig edges inserted",
          pid, inserted, edges_inserted, sig_edges)


def _build_graphs(pid, proj, repo_dir, user_key=None):
    """Run graphify + CRG build, parse results, generate HTML - shared by clone and pull.
    
    user_key: passed from caller to avoid accessing Flask session in worker threads.
    """
    # graphify update - stream output to temp log file (avoids RAM buffering)
    _vmsg("GRAPHIFY START pid=%d - graphify update . (cwd=%s)", pid, repo_dir)
    graphify_env = {**os.environ, "GRAPHIFY_MAX_WORKERS": os.environ.get("GRAPHIFY_MAX_WORKERS", "4")}
    gf_log = os.path.join(TEMP_DIR, f"graphify-{pid}-{int(time.time())}.log")
    try:
        with open(gf_log, "w") as logf:
            r = subprocess.run(["graphify", "update", "."], cwd=repo_dir,
                             stdout=logf, stderr=subprocess.STDOUT, timeout=300, env=graphify_env)
        if r.returncode != 0:
            _vmsg("GRAPHIFY WARN pid=%d - rc=%d (continuing with partial data)", pid, r.returncode)
            app.logger.warning("graphify update failed (rc=%d): %s", r.returncode, _tail_log(gf_log))
        else:
            _vmsg("GRAPHIFY OK pid=%d", pid)
    except subprocess.TimeoutExpired:
        _vmsg("GRAPHIFY TIMEOUT pid=%d - 300s exceeded (continuing)", pid)
        app.logger.warning("graphify update timed out after 300s - continuing with partial data")
    except FileNotFoundError:
        _vmsg("GRAPHIFY SKIP pid=%d - graphify CLI not found", pid)
        app.logger.warning("graphify CLI not found - skipping graph build")

    # code-review-graph build - stream output to temp log file
    _vmsg("CRG START pid=%d - code-review-graph build (cwd=%s)", pid, repo_dir)

    # Write .code-review-graphignore to exclude build artifacts from indexing
    ignore_path = os.path.join(repo_dir, ".code-review-graphignore")
    try:
        with open(ignore_path, "w", encoding="utf-8") as igf:
            igf.write(
                "# Auto-generated by Intelligraph — excludes build artifacts from CRG index\n"
                "build-resources/**\nbundle/**\ndevtools/**\nredux-dev-tools/**\n"
                "out/**\n.nuxt/**\n.cache/**\n*.chunk.js\n*.bundle.js\n*.pack.js\n"
                "*.dev.js\n*.umd.js\n**/generated/**\n**/codegen/**\n**/__generated__/**\n"
                "*.ngfactory.ts\n*.ngstyle.ts\n*.shim.ngstyle.ts\nwebpack/**\n.vite/**\n"
            )
    except Exception:
        pass

    crg_env = {**os.environ, "CRG_PARSE_WORKERS": os.environ.get("CRG_PARSE_WORKERS", "4")}
    crg_log = os.path.join(TEMP_DIR, f"crg-{pid}-{int(time.time())}.log")
    try:
        with open(crg_log, "w") as logf:
            r = subprocess.run(["code-review-graph", "build"], cwd=repo_dir,
                              stdout=logf, stderr=subprocess.STDOUT, timeout=300, env=crg_env)
        if r.returncode != 0:
            _vmsg("CRG WARN pid=%d - rc=%d (continuing with partial data)", pid, r.returncode)
            app.logger.warning("code-review-graph build failed (rc=%d): %s", r.returncode, _tail_log(crg_log))
        else:
            _vmsg("CRG OK pid=%d", pid)
    except subprocess.TimeoutExpired:
        _vmsg("CRG TIMEOUT pid=%d - 300s exceeded (continuing)", pid)
        app.logger.warning("code-review-graph build timed out after 300s - continuing with partial data")
    except FileNotFoundError:
        _vmsg("CRG SKIP pid=%d - code-review-graph CLI not found", pid)
        app.logger.warning("code-review-graph CLI not found - skipping CRG build")

    # Parse results
    _vmsg("PARSE START pid=%d - reading graph.json + graph.db", pid)
    gf_path = os.path.join(repo_dir, "graphify-out", "graph.json")
    crg_path = os.path.join(repo_dir, ".code-review-graph", "graph.db")

    if os.path.exists(gf_path):
        with open(gf_path) as f:
            proj["graphify_data"] = json.load(f)
        proj["nodes"] = len(proj["graphify_data"].get("nodes", []))
        proj["edges"] = len(proj["graphify_data"].get("links", []))
        _vmsg("PARSE graph.json pid=%d - nodes=%d edges=%d", pid, proj["nodes"], proj["edges"])
    else:
        _vmsg("PARSE graph.json pid=%d - NOT FOUND", pid)

    if os.path.exists(crg_path):
        proj["crg_db_path"] = crg_path
        import sqlite3
        conn = sqlite3.connect(f"file:{crg_path}?mode=ro", uri=True)
        cn = conn.execute("SELECT COUNT(*) FROM nodes").fetchone()[0]
        ce = conn.execute("SELECT COUNT(*) FROM edges").fetchone()[0]
        conn.close()
        proj["nodes"] = max(proj["nodes"], cn)
        proj["crg_nodes"] = cn
        proj["edges"] = max(proj["edges"], ce)
        _vmsg("PARSE graph.db pid=%d - crg_nodes=%d crg_edges=%d", pid, cn, ce)
    else:
        _vmsg("PARSE graph.db pid=%d - NOT FOUND", pid)

    # ── Store source code snippets in CRG DB for later retrieval ──
    # Reads source files from repo_dir before it's deleted, stores ~500 char
    # snippets per node. Enables code snippets in lightweight path + MCP tools.
    if os.path.exists(crg_path) and repo_dir:
        snip_conn = None
        try:
            snip_conn = sqlite3.connect(crg_path)
            # Schema v2: keyed by qualified_name (unambiguous). Falls back to
            # node_name|file_path when qualified_name is NULL. v1 (node_name PK)
            # is migrated by DROP + CREATE so duplicate-name collisions are fixed.
            try:
                snip_conn.execute("DROP TABLE IF EXISTS node_snippets")
            except Exception:
                pass
            snip_conn.execute(
                "CREATE TABLE node_snippets ("
                "qualified_name TEXT PRIMARY KEY, "
                "node_name TEXT, "
                "file_path TEXT, "
                "line_start INTEGER, "
                "line_end INTEGER, "
                "snippet TEXT)"
            )
            snip_conn.execute("CREATE INDEX idx_snippet_name ON node_snippets(node_name)")
            snip_conn.execute("CREATE INDEX idx_snippet_file ON node_snippets(file_path)")
            _post_process_ts_symbols(snip_conn, repo_dir, pid)
            nodes_with_lines = snip_conn.execute(
                "SELECT name, qualified_name, file_path, line_start, line_end FROM nodes "
                "WHERE line_start IS NOT NULL AND file_path IS NOT NULL AND name IS NOT NULL"
            ).fetchall()
            from collections import defaultdict as _defaultdict
            file_groups = _defaultdict(list)
            for n in nodes_with_lines:
                file_groups[n[2]].append(n)
            stored = 0
            for fp, node_list in file_groups.items():
                full_path = fp if os.path.isabs(fp) else os.path.join(repo_dir, fp)
                if not os.path.isfile(full_path):
                    continue
                try:
                    with open(full_path, "r", errors="replace") as src_f:
                        lines = src_f.readlines()
                except Exception:
                    continue
                for n in node_list:
                    start = max(0, (n[3] or 1) - 1)
                    end = min(len(lines), n[4] or start + 20)
                    snippet = "".join(lines[start:end])[:500]
                    if not snippet.strip():
                        continue
                    qname = n[1] or f"{n[0]}|{n[2]}"
                    snip_conn.execute(
                        "INSERT OR REPLACE INTO node_snippets "
                        "(qualified_name, node_name, file_path, line_start, line_end, snippet) "
                        "VALUES (?, ?, ?, ?, ?, ?)",
                        (qname, n[0], n[2], n[3], n[4], snippet)
                    )
                    stored += 1
            snip_conn.commit()
            _vmsg("SNIPPETS pid=%d - stored %d snippets from %d files", pid, stored, len(file_groups))
        except Exception as e:
            _vmsg("SNIPPETS pid=%d - failed: %s", pid, str(e)[:200])
        finally:
            if snip_conn is not None:
                snip_conn.close()

    # Generate graph.html with CRG-enriched community labels
    pre_built_html = os.path.join(repo_dir, "graphify-out", "graph.html") if repo_dir else None
    if proj.get("graphify_data"):
        try:
            import graphify
            import graphify.export as gf_export
            G = graphify.build_from_json(proj["graphify_data"])
            if G and G.number_of_nodes() > 0:
                comms = {}
                for nid, ndata in G.nodes(data=True):
                    cid = ndata.get("community", 0)
                    if cid not in comms:
                        comms[cid] = []
                    comms[cid].append(nid)
                crg_path = proj.get("crg_db_path") or (os.path.join(repo_dir, ".code-review-graph", "graph.db") if repo_dir else None)
                community_labels = _enrich_community_labels(proj["graphify_data"], crg_path)
                for cid in comms:
                    if cid not in community_labels or not community_labels[cid]:
                        community_labels[cid] = f"Community {cid}"
                html_path = f"{TEMP_DIR}/intelligraph-gf-html-{user_key or 'unknown'}-{pid}-{int(time.time())}.html"
                gf_export.to_html(G, comms, html_path, community_labels=community_labels, node_limit=VIZ_NODE_LIMIT)
                proj["graph_html_path"] = html_path
                if pre_built_html and os.path.exists(pre_built_html):
                    os.remove(pre_built_html)
        except Exception as e:
            app.logger.warning("graph.html generation failed: %s", e, exc_info=True)

    # Nx workspace detection (uses global nx binary from Docker image - no npm install needed)
    try:
        from nx_adapter import extract_nx_context
        nx_ctx = extract_nx_context(repo_dir)
        if nx_ctx.get("available"):
            proj["nx_metadata"] = {k: v for k, v in nx_ctx.items() if k != "raw"}
            proj["nx_raw"] = nx_ctx.get("raw", {})
            proj["workspace_type"] = "nx"
            proj["nx_available"] = True
        else:
            proj["workspace_type"] = "standard"
            proj["nx_available"] = False
    except Exception as e:
        proj["workspace_type"] = "standard"
        proj["nx_available"] = False
        app.logger.warning("Nx detection failed (non-fatal): %s", str(e)[:200])
    if "nx_metadata" not in proj:
        proj["nx_metadata"] = {}

    # ── Build node_modules .d.ts index (before repo_dir is deleted) ──
    if repo_dir:
        try:
            nm_index_path = os.path.join(ARTIFACTS_DIR, str(pid), "nm_index.db")
            os.makedirs(os.path.dirname(nm_index_path), exist_ok=True)
            _build_nm_index(repo_dir, nm_index_path)
            # Verify it actually has symbols
            if os.path.isfile(nm_index_path):
                try:
                    _verify = sqlite3.connect(nm_index_path)
                    _cnt = _verify.execute("SELECT COUNT(*) FROM nm_symbols").fetchone()[0]
                    _verify.close()
                    if _cnt == 0:
                        _vmsg("NM INDEX pid=%d - WARNING: 0 symbols found (node_modules may have no .d.ts files)", pid)
                    else:
                        proj["nm_index_path"] = nm_index_path
                        _vmsg("NM INDEX pid=%d - built at %s (%d symbols)", pid, nm_index_path, _cnt)
                except Exception:
                    proj["nm_index_path"] = nm_index_path
                    _vmsg("NM INDEX pid=%d - built at %s (count check failed)", pid, nm_index_path)
            else:
                _vmsg("NM INDEX pid=%d - WARNING: build did not create file", pid)
        except Exception as e:
            _vmsg("NM INDEX pid=%d - FAILED: %s", pid, str(e)[:300])

    # ── Relocate artifacts + delete repo_dir (saves disk + RAM) ──
    _relocate_artifacts(pid, proj, repo_dir)


def _relocate_artifacts(pid, proj, repo_dir):
    """Move graph.json, graph.db, graph.html to ARTIFACTS_DIR and delete repo_dir.

    Skipped when KEEP_REPO_AFTER_BUILD=True (Nx MCP needs node_modules live).
    """
    if not repo_dir or not os.path.isdir(repo_dir):
        _vmsg("RELOCATE SKIP pid=%d - repo_dir missing or not a dir", pid)
        return

    try:
        import ig_bridge
        ig_stats = ig_bridge.build_project_index(pid, proj, repo_dir, ARTIFACTS_DIR)
        _vmsg("INDEX pid=%d - %s", pid, ig_stats)
    except Exception as e:
        app.logger.exception("intelligraph index build failed for project %s", pid)
        _vmsg("INDEX FAILED pid=%d - %s", pid, e)

    _vmsg("RELOCATE START pid=%d - moving artifacts to %s", pid, ARTIFACTS_DIR)
    artifacts_proj_dir = os.path.join(ARTIFACTS_DIR, str(pid))
    os.makedirs(artifacts_proj_dir, exist_ok=True)

    # Move graph.json
    gf_src = os.path.join(repo_dir, "graphify-out", "graph.json")
    if os.path.exists(gf_src):
        gf_dst = os.path.join(artifacts_proj_dir, "graph.json")
        shutil.move(gf_src, gf_dst)
        proj["graphify_path"] = gf_dst
        _vmsg("RELOCATE graph.json pid=%d - moved to %s", pid, gf_dst)

    # Move graph.db
    crg_src = os.path.join(repo_dir, ".code-review-graph", "graph.db")
    if os.path.exists(crg_src):
        crg_dst = os.path.join(artifacts_proj_dir, "graph.db")
        shutil.move(crg_src, crg_dst)
        proj["crg_db_path"] = crg_dst
        _vmsg("RELOCATE graph.db pid=%d - moved to %s", pid, crg_dst)

    # Move graph.html (pre-built by graphify CLI) — skip if we already generated enriched HTML
    html_src = os.path.join(repo_dir, "graphify-out", "graph.html")
    if os.path.exists(html_src) and not proj.get("graph_html_path"):
        html_dst = os.path.join(artifacts_proj_dir, "graph.html")
        shutil.move(html_src, html_dst)
        proj["graph_html_path"] = html_dst
        _vmsg("RELOCATE graph.html pid=%d - moved to %s", pid, html_dst)

    # Delete repo_dir unless Nx MCP needs it
    if KEEP_REPO_AFTER_BUILD:
        _vmsg("RELOCATE SKIP DELETE pid=%d - keeping repo_dir (NX_MCP=true)", pid)
        app.logger.info("Keeping repo_dir (INTELLIGRAPH_ENABLE_NX_MCP=true): %s", repo_dir)
    else:
        _vmsg("RELOCATE DELETE pid=%d - removing repo_dir %s", pid, repo_dir)
        proj["original_repo_dir"] = repo_dir  # save for path rewriting (MCP)
        _rmtree_hard(repo_dir)
        proj["repo_dir"] = None
        _vmsg("RELOCATE DONE pid=%d - artifacts at %s, repo_dir deleted", pid, artifacts_proj_dir)
        app.logger.info("Repo dir deleted after artifact relocation: pid=%d artifacts=%s", pid, artifacts_proj_dir)


@app.route("/projects/<int:pid>/pull", methods=["POST"])
def pull_project(pid):
    """Pull latest from git and rebuild graph + CRG for an existing cloned project.
    
    Accepts optional {branch: "name"} to switch branches.
    If repo_dir was deleted (post-build cleanup), creates a fresh temp clone.
    """
    try:
        proj = _projects().get(pid)
        if not proj:
            return jsonify({"error": "project not found"}), 404
        repo_dir = proj.get("repo_dir")
        git_url = proj.get("git_url", "")
        if not git_url:
            return jsonify({"error": "not a cloned project (no git_url)"}), 400

        data = request.get_json(silent=True) or {}
        # no branch given means "the latest of the branch this project is on", not the remote's default
        target_branch = (data.get("branch") or "").strip() or (proj.get("branch") or "")
        if target_branch and not _valid_branch(target_branch):
            return jsonify({"error": "invalid_branch", "message": "That is not a valid branch name."}), 400

        _vmsg("PULL START pid=%d name=%s url=%s branch=%s", pid, proj.get("name"), git_url, target_branch or "(default)")
        proj["status"] = "pulling"
        _save_project(pid, proj)

        git_env = _git_env()
        # Use stored Bitbucket token first (the one provided during clone),
        # then fall back to SSO session token
        access_token = _load_fetch_token(pid, uk=_user_key()) or session.get("sso_access_token", "") or ""
        auth_mode = proj.get("auth_mode", "")
        use_bearer = auth_mode == "bitbucket_datacenter_bearer"
        git_auth = _git_auth_args(access_token=access_token if use_bearer else None) if access_token else []

        # Build clone_url with token embedded for non-bearer auth (same as clone)
        clone_url = git_url
        if not use_bearer and "bitbucket" in git_url.lower() and access_token:
            try:
                host = git_url.split("://", 1)[-1].split("/", 1)[0]
                path = git_url.split("://", 1)[-1].split("/", 1)[1]
                clone_url = f"https://x-token-auth:{access_token}@{host}/{path}"
            except (ValueError, IndexError):
                app.logger.warning("Could not parse git URL for token embedding")

        # If repo_dir was deleted after build, re-clone to a fresh temp dir
        if not repo_dir or not os.path.isdir(repo_dir):
            _vmsg("PULL RE-CLONE pid=%d - repo_dir was deleted, re-cloning", pid)
            repo_dir = os.path.join(REPO_DIR, f"{_user_key()}-{pid}-pull-{uuid.uuid4().hex[:12]}")
            os.makedirs(repo_dir)
            clone_cmd = ["git"] + git_auth + ["clone", "--depth", "1"]
            if target_branch:
                clone_cmd += ["--branch", target_branch]
            clone_cmd += [clone_url, repo_dir]
            r = subprocess.run(clone_cmd,
                             capture_output=True, text=True, timeout=120, env=git_env)
            if r.returncode != 0:
                _vmsg("PULL RE-CLONE FAIL pid=%d - %s", pid, (r.stderr or "")[:200])
                proj["status"] = "ready"
                _save_project(pid, proj)
                _rmtree_hard(repo_dir)
                err_lower = (r.stderr or "").lower()
                if any(p in err_lower for p in ("401", "403", "authentication", "access denied", "could not read", "authorization")):
                    return jsonify({"error": "token_expired_or_invalid", "message": "Your Bitbucket access token has expired or is invalid. Please update it."}), 401
                return jsonify({"error": "pull_failed", "message": redact_secret(r.stderr[:500], access_token)}), 500
            proj["repo_dir"] = repo_dir
            if target_branch:
                proj["branch"] = target_branch
            _vmsg("PULL RE-CLONE OK pid=%d - repo at %s", pid, repo_dir)
        else:
            _vmsg("PULL FETCH pid=%d - git fetch + reset (repo_dir exists)", pid)
            fetch_cmd = ["git"] + git_auth + ["fetch", "--depth", "1", "origin"]
            if target_branch:
                fetch_cmd += [target_branch]
            r = subprocess.run(fetch_cmd,
                             capture_output=True, text=True, timeout=120, env=git_env, cwd=repo_dir)
            if r.returncode != 0:
                _vmsg("PULL FETCH FAIL pid=%d - %s", pid, (r.stderr or "")[:200])
                proj["status"] = "ready"
                _save_project(pid, proj)
                err_lower = (r.stderr or "").lower()
                if any(p in err_lower for p in ("401", "403", "authentication", "access denied", "could not read", "authorization")):
                    return jsonify({"error": "token_expired_or_invalid", "message": "Your Bitbucket access token has expired or is invalid. Please update it."}), 401
                return jsonify({"error": "pull_failed", "message": redact_secret(r.stderr[:500], access_token)}), 500
            # a shallow single-branch clone has no origin/<other-branch>; what was just fetched is FETCH_HEAD
            reset_ref = "FETCH_HEAD" if target_branch else "origin/HEAD"
            r = subprocess.run(["git", "reset", "--hard", reset_ref],
                             capture_output=True, text=True, timeout=60, env=git_env, cwd=repo_dir)
            if r.returncode != 0 and not target_branch:
                _vmsg("PULL RESET origin/HEAD FAIL pid=%d - trying default branch", pid)
                r2 = subprocess.run(["git", "symbolic-ref", "refs/remotes/origin/HEAD"],
                                  capture_output=True, text=True, timeout=10, env=git_env, cwd=repo_dir)
                if r2.returncode == 0:
                    default_branch = r2.stdout.strip().split("origin/")[-1]
                    r = subprocess.run(["git", "reset", "--hard", f"origin/{default_branch}"],
                                     capture_output=True, text=True, timeout=60, env=git_env, cwd=repo_dir)
            if r.returncode != 0:
                _vmsg("PULL RESET FAIL pid=%d - %s", pid, (r.stderr or "")[:200])
                proj["status"] = "ready"
                _save_project(pid, proj)
                return jsonify({"error": "pull_failed", "message": redact_secret(r.stderr[:500], access_token)}), 500
            if target_branch:
                proj["branch"] = target_branch
            _vmsg("PULL FETCH OK pid=%d", pid)

        # Rebuild graphs (shared logic)
        _vmsg("PULL BUILD pid=%d - rebuilding graphs", pid)
        uk = _user_key()
        _record_revision(proj, repo_dir, keep_branch=bool(target_branch))
        _build_graphs(pid, proj, repo_dir, user_key=uk)

        proj["status"] = "ready"
        _save_project(pid, proj)
        _projects()[pid] = proj

        return jsonify(_project_summary(pid, proj))
    except Exception as e:
        import traceback
        app.logger.warning("Pull error [%s]: %s\n%s", _user_key(), str(e)[:500], traceback.format_exc())
        try:
            proj = _projects().get(pid)
            if proj:
                proj["status"] = "ready"
                _save_project(pid, proj)
        except Exception:
            pass
        return jsonify({"error": str(e)[:500]}), 500


@app.route("/projects/<int:pid>/branches")
def project_branches(pid):
    """List remote branches for a cloned project using git ls-remote."""
    proj = _projects().get(pid) or _get_shared_project(pid)
    if not proj:
        return jsonify({"error": "project not found"}), 404
    git_url = proj.get("git_url", "")
    if not git_url:
        return jsonify({"error": "not a cloned project (no git_url)"}), 400
    try:
        access_token = _load_fetch_token(pid, uk=_user_key()) or session.get("sso_access_token", "") or ""
        auth_mode = proj.get("auth_mode", "")
        use_bearer = auth_mode == "bitbucket_datacenter_bearer"
        git_auth = _git_auth_args(access_token=access_token if use_bearer else None) if access_token else []
        clone_url = git_url
        if not use_bearer and "bitbucket" in git_url.lower() and access_token:
            try:
                host = git_url.split("://", 1)[-1].split("/", 1)[0]
                path = git_url.split("://", 1)[-1].split("/", 1)[1]
                clone_url = f"https://x-token-auth:{access_token}@{host}/{path}"
            except (ValueError, IndexError):
                pass
        r = subprocess.run(["git"] + git_auth + ["ls-remote", "--symref", clone_url, "HEAD", "refs/heads/*"],
                         capture_output=True, text=True, timeout=30, env=_git_env())
        if r.returncode != 0:
            err_lower = (r.stderr or "").lower()
            if any(p in err_lower for p in ("401", "403", "authentication", "access denied", "could not read", "authorization")):
                return jsonify({"error": "token_expired_or_invalid", "message": "Your Bitbucket access token has expired or is invalid."}), 401
            return jsonify({"error": "branch_list_failed", "message": redact_secret((r.stderr or "")[:500], access_token)}), 500
        heads, default = {}, ""
        for line in r.stdout.strip().split("\n"):
            if line.startswith("ref: refs/heads/") and line.endswith("\tHEAD"):
                default = line[len("ref: refs/heads/"):].split("\t")[0]
            elif "\trefs/heads/" in line:
                sha, ref = line.split("\t", 1)
                heads[ref[len("refs/heads/"):]] = sha
        # a project cloned before branches were recorded sits on the default branch
        current = proj.get("branch") or default
        commit = proj.get("commit", "")
        remote_sha = heads.get(current, "")
        return jsonify({
            "branches": sorted(heads), "heads": heads, "default": default,
            "current": current, "current_commit": commit,
            "commit_date": proj.get("commit_date", ""), "commit_subject": proj.get("commit_subject", ""),
            "built_at": proj.get("built_at", ""),
            # the remote branch has moved since this project was built
            "update_available": bool(commit and remote_sha and remote_sha != commit),
            "branch_deleted": bool(current and heads and current not in heads),
        })
    except subprocess.TimeoutExpired:
        return jsonify({"error": "branch_list_timeout", "message": "Timed out listing branches."}), 504
    except Exception as e:
        return jsonify({"error": str(e)[:500]}), 500

@app.route("/projects/<int:pid>", methods=["GET"])
def get_project(pid):
    proj = _projects().get(pid) or _get_shared_project(pid)
    if not proj:
        return jsonify({"error": "project not found"}), 404
    return jsonify(_project_summary(pid, proj))


@app.route("/projects/<int:pid>", methods=["PATCH"])
def rename_project(pid):
    proj = _projects().get(pid)
    if not proj:
        return jsonify({"id": pid, "name": ""}), 200
    data = request.get_json(force=True)
    name = data.get("name", "").strip()
    if not name:
        return jsonify({"error": "name required"}), 400
    proj["name"] = name
    _save_project(pid, proj)
    return jsonify({"id": pid, "name": name})


@app.route("/projects/<int:pid>", methods=["DELETE"])
def delete_project(pid):
    """Remove the project from the current user's view.
    If no more members remain, clean up artifacts + DB rows for good."""
    _vmsg("DELETE START pid=%d", pid)
    uk = _user_key()
    proj = _projects().pop(pid, None)

    # Remove current user's membership
    try:
        conn = _db_conn()
        conn.execute("DELETE FROM project_members WHERE project_id=? AND user_key=?", (pid, uk))
        conn.execute("DELETE FROM fetch_tokens_v2 WHERE project_id=? AND user_key=?", (pid, uk))
        conn.commit()
    except Exception:
        pass

    # Check if any members remain
    remaining_members = 0
    try:
        row = conn.execute("SELECT COUNT(*) as cnt FROM project_members WHERE project_id=?", (pid,)).fetchone()
        remaining_members = row["cnt"] if row else 0
    except Exception:
        pass

    # Also check if the owner still has it (owner might not be in project_members)
    try:
        owner_row = conn.execute("SELECT 1 FROM projects WHERE id=? AND user_key=?", (pid, uk)).fetchone()
        if owner_row and remaining_members == 0:
            # Owner is deleting their own project — remove from projects table so full cleanup runs
            conn.execute("DELETE FROM projects WHERE id=? AND user_key=?", (pid, uk))
            conn.commit()
    except Exception:
        pass

    if remaining_members == 0:
        # Last user out — clean up everything
        _vmsg("DELETE LAST MEMBER pid=%d - full cleanup", pid)
        if proj:
            if proj.get("repo_dir"):
                _vmsg("DELETE pid=%d - removing repo_dir %s", pid, proj["repo_dir"])
                _rmtree_hard(proj["repo_dir"])
            artifacts_proj_dir = os.path.join(ARTIFACTS_DIR, str(pid))
            _vmsg("DELETE pid=%d - removing artifacts %s", pid, artifacts_proj_dir)
            _rmtree_hard(artifacts_proj_dir)
            # Clean individual artifact files not in artifacts dir (e.g., in TEMP_DIR)
            for path_key in ("graph_html_path", "graphify_path", "crg_db_path"):
                p = proj.get(path_key)
                if p and os.path.exists(p):
                    try:
                        norm_p = os.path.normpath(p)
                        norm_art = os.path.normpath(artifacts_proj_dir)
                        if not norm_p.startswith(norm_art):
                            if os.path.isfile(p):
                                os.unlink(p)
                            elif os.path.isdir(p):
                                _rmtree_hard(p)
                            _vmsg("DELETE pid=%d - removed %s=%s", pid, path_key, p)
                    except Exception as e:
                        _vmsg("DELETE pid=%d - could not remove %s: %s", pid, path_key, e)
            # Clean temp files matching this pid
            if os.path.isdir(TEMP_DIR):
                for entry in os.listdir(TEMP_DIR):
                    if f"-{pid}-" in entry or f"-{pid}." in entry or entry.endswith(f"-{pid}.html"):
                        try:
                            fp = os.path.join(TEMP_DIR, entry)
                            if os.path.isfile(fp):
                                os.unlink(fp)
                            elif os.path.isdir(fp):
                                _rmtree_hard(fp)
                        except Exception:
                            pass
        _delete_fetch_token(pid)  # cleans all remaining tokens
        try:
            conn.execute("DELETE FROM projects WHERE id=?", (pid,))
            conn.execute("DELETE FROM project_share_keys WHERE project_id=?", (pid,))
            conn.execute("DELETE FROM project_members WHERE project_id=?", (pid,))
            conn.execute("DELETE FROM fetch_tokens_v2 WHERE project_id=?", (pid,))
            conn.execute("DELETE FROM mcp_tokens WHERE project_id=?", (pid,))
            conn.commit()
        except Exception as e:
            app.logger.warning("DB delete failed: %s", e)
    else:
        _vmsg("DELETE pid=%d - %d members remain, keeping project alive", pid, remaining_members)
    _vmsg("DELETE DONE pid=%d", pid)
    return jsonify({"status": "deleted"})


@app.route("/projects/<int:pid>/token", methods=["POST"])
def update_project_token(pid):
    """Update the Bitbucket HTTP access token for the current user.
    Verifies the token with git ls-remote before storing."""
    proj = _projects().get(pid) or _get_shared_project(pid)
    if not proj:
        return jsonify({"error": "project not found"}), 404
    data = request.get_json(force=True) or {}
    token = (data.get("token") or "").strip()
    if not token:
        return jsonify({"error": "token required"}), 400
    git_url = proj.get("git_url", "")
    if not git_url:
        return jsonify({"error": "not a cloned project"}), 400

    # Verify token with git ls-remote preflight
    _ssl = "true" if GIT_SSL_VERIFY else "false"
    git_auth = ["-c", f"http.sslVerify={_ssl}", "-c", f"http.extraHeader=Authorization: Bearer {token}"]
    git_env = _git_env()
    r = subprocess.run(["git"] + git_auth + ["ls-remote", git_url],
                       capture_output=True, text=True, timeout=30, env=git_env)
    if r.returncode != 0:
        err_lower = (r.stderr or "").lower()
        if any(p in err_lower for p in ("401", "403", "authentication", "access denied")):
            return jsonify({"error": "bitbucket_auth_failed", "message": "Bitbucket rejected the token."}), 401
        return jsonify({"error": "preflight_failed", "message": redact_secret(r.stderr[:300], token)}), 500

    # Store token (Fernet-encrypted, per-user)
    _store_fetch_token(pid, token, uk=_user_key())
    _vmsg("TOKEN UPDATED pid=%d user=%s", pid, _user_key())
    return jsonify({"status": "ok", "message": "Token updated successfully"})


# ── MCP token endpoints ───────────────────────────────────────────

def _store_mcp_token(pid, user_key, token):
    conn = _db_conn()
    conn.execute(
        "INSERT OR REPLACE INTO mcp_tokens(project_id, user_key, token, created_at) VALUES(?, ?, ?, ?)",
        (pid, user_key, token, datetime.now(timezone.utc).isoformat())
    )
    conn.commit()


@app.route("/projects/<int:pid>/mcp-token", methods=["POST"])
def create_mcp_token(pid):
    """Generate an MCP API token for a project. Requires SSO auth.

    The token is stored in the mcp_tokens table and allows the MCP
    client to call /api/ endpoints and download the snapshot without a session cookie.
    Scoped per-project, revocable.

    On each generate, any previous token for this project (across ALL
    user_keys) is deleted first — guaranteeing exactly one active token
    per project. This prevents stale-token accumulation when the user_key
    drifts (anon session regeneration, SSO sub changes) and implements
    "disable old + assign new" semantics for the local MCP single-user flow.
    """
    proj = _projects().get(pid) or _get_shared_project(pid)
    if not proj:
        return jsonify({"error": "project not found"}), 404
    uk = _user_key()
    token = "mcp_" + secrets.token_urlsafe(32)
    conn = _db_conn()
    conn.execute("DELETE FROM mcp_tokens WHERE project_id=?", (pid,))
    _store_mcp_token(pid, uk, token)
    _vmsg("MCP TOKEN CREATED pid=%d user=%s (old tokens cleared)", pid, uk)
    return jsonify({"mcp_token": token, "project_id": pid})


@app.route("/projects/<int:pid>/mcp-token", methods=["GET"])
def get_mcp_token(pid):
    """Return the current MCP token for this project + user. Requires SSO auth.

    Lets the UI repopulate the token field on a fresh browser/session so
    the user does not need to regenerate (which would invalidate the old
    token they may still have wired into their MCP config).
    """
    proj = _projects().get(pid) or _get_shared_project(pid)
    if not proj:
        return jsonify({"error": "project not found"}), 404
    uk = _user_key()
    try:
        conn = _db_conn()
        row = conn.execute(
            "SELECT token FROM mcp_tokens WHERE project_id=? AND user_key=?",
            (pid, uk),
        ).fetchone()
    except Exception:
        row = None
    return jsonify({"token": (row["token"] if row else ""), "mcp_token": (row["token"] if row else ""), "project_id": pid})


@app.route("/projects/<int:pid>/mcp-token", methods=["DELETE"])
def revoke_mcp_token(pid):
    """Revoke the MCP API token for a project. Requires SSO auth."""
    proj = _projects().get(pid) or _get_shared_project(pid)
    if not proj:
        return jsonify({"error": "project not found"}), 404
    uk = _user_key()
    conn = _db_conn()
    conn.execute("DELETE FROM mcp_tokens WHERE project_id=? AND user_key=?", (pid, uk))
    conn.commit()
    _vmsg("MCP TOKEN REVOKED pid=%d user=%s", pid, uk)
    return jsonify({"status": "ok", "message": "MCP token revoked"})


# ── Script path + Docker prefix endpoints ───────────────────────

@app.route("/projects/<int:pid>/script-path", methods=["POST"])
def save_script_path(pid):
    """Save the user's local script path for MCP config generation.

    The script path is where the user saved mcp_server_standalone.py
    on their local machine. Its directory is the local repo root.
    Stored per-project, per-user so it persists across sessions.
    """
    proj = _projects().get(pid) or _get_shared_project(pid)
    if not proj:
        return jsonify({"error": "project not found"}), 404
    data = request.get_json(force=True) or {}
    raw_path = (data.get("script_path") or "").strip()
    # Strip surrounding quotes (both " and ')
    raw_path = raw_path.strip('"').strip("'").strip()
    uk = _user_key()
    conn = _db_conn()
    conn.execute(
        "INSERT OR REPLACE INTO script_paths(project_id, user_key, script_path, updated_at) VALUES(?, ?, ?, ?)",
        (pid, uk, raw_path, datetime.now(timezone.utc).isoformat())
    )
    conn.commit()
    _vmsg("SCRIPT PATH SAVED pid=%d user=%s path=%s", pid, uk, raw_path)
    return jsonify({"script_path": raw_path, "project_id": pid})


@app.route("/projects/<int:pid>/script-path", methods=["GET"])
def get_script_path(pid):
    """Return the saved script path for this project + user."""
    proj = _projects().get(pid) or _get_shared_project(pid)
    if not proj:
        return jsonify({"error": "project not found"}), 404
    uk = _user_key()
    try:
        conn = _db_conn()
        row = conn.execute(
            "SELECT script_path FROM script_paths WHERE project_id=? AND user_key=?",
            (pid, uk),
        ).fetchone()
    except Exception:
        row = None
    return jsonify({"script_path": (row["script_path"] if row else ""), "project_id": pid})


@app.route("/projects/<int:pid>/docker-prefix", methods=["GET"])
def get_docker_prefix(pid):
    """Return the Docker repo_dir prefix for this project.

    The MCP server uses this to strip Docker-absolute paths from
    search/node/impact results and rewrite them as local paths.
    """
    proj = _projects().get(pid) or _get_shared_project(pid)
    if not proj:
        return jsonify({"error": "project not found"}), 404
    docker_prefix = proj.get("original_repo_dir") or proj.get("repo_dir") or ""
    return jsonify({"docker_prefix": docker_prefix, "project_id": pid})


# ── Share key endpoints ──────────────────────────────────────────

def _generate_share_key(pid):
    """Generate a share key: <pid>-<8 random chars>."""
    return f"{pid}-{secrets.token_urlsafe(6)}"


@app.route("/projects/<int:pid>/share", methods=["POST"])
def create_share_link(pid):
    """Generate a share key for a project. Returns the key to share with others."""
    proj = _projects().get(pid)
    if not proj:
        return jsonify({"error": "project not found"}), 404
    share_key = _generate_share_key(pid)
    try:
        conn = _db_conn()
        # Remove old share keys for this project
        conn.execute("DELETE FROM project_share_keys WHERE project_id=?", (pid,))
        conn.execute(
            "INSERT INTO project_share_keys(project_id, share_key, created_at) VALUES(?, ?, ?)",
            (pid, share_key, datetime.now(timezone.utc).isoformat())
        )
        conn.commit()
        _vmsg("SHARE CREATED pid=%d key=%s", pid, share_key)
    except Exception as e:
        return jsonify({"error": "share_failed", "message": str(e)[:200]}), 500
    return jsonify({"share_key": share_key, "project_id": pid, "project_name": proj.get("name", "")})


@app.route("/share/join", methods=["POST"])
def join_shared_project():
    """Join a shared project using a share key.
    Requires SSO auth + a Bitbucket HTTP access token (for private repos)."""
    data = request.get_json(force=True) or {}
    share_key = (data.get("share_key") or "").strip()
    bitbucket_token = (data.get("bitbucket_token") or data.get("token") or "").strip()
    if not share_key:
        return jsonify({"error": "share_key required"}), 400

    # Look up the share key
    try:
        conn = _db_conn()
        row = conn.execute(
            "SELECT project_id FROM project_share_keys WHERE share_key = ?", (share_key,)
        ).fetchone()
        if not row:
            return jsonify({"error": "invalid_share_key", "message": "Share key not found or revoked."}), 404
        pid = row["project_id"]
    except Exception as e:
        return jsonify({"error": "lookup_failed", "message": str(e)[:200]}), 500

    # Get the project data
    try:
        proj_row = conn.execute("SELECT user_key, data FROM projects WHERE id = ?", (pid,)).fetchone()
        if not proj_row:
            return jsonify({"error": "project_not_found"}), 404
        proj = json.loads(proj_row["data"])
        git_url = proj.get("git_url", "")
    except Exception:
        return jsonify({"error": "project_load_failed"}), 500

    uk = _user_key()
    # Already a member?
    try:
        existing = conn.execute(
            "SELECT 1 FROM project_members WHERE project_id=? AND user_key=?", (pid, uk)
        ).fetchone()
        if existing:
            return jsonify({"status": "already_member", "project_id": pid, "message": "You already have access to this project."})
    except Exception:
        pass

    # If it's a Bitbucket repo, verify the user's token
    if bitbucket_token and git_url:
        _ssl = "true" if GIT_SSL_VERIFY else "false"
        git_auth = ["-c", f"http.sslVerify={_ssl}", "-c", f"http.extraHeader=Authorization: Bearer {bitbucket_token}"]
        git_env = _git_env()
        r = subprocess.run(["git"] + git_auth + ["ls-remote", git_url],
                           capture_output=True, text=True, timeout=30, env=git_env)
        if r.returncode != 0:
            err_lower = (r.stderr or "").lower()
            if any(p in err_lower for p in ("401", "403", "authentication", "access denied")):
                return jsonify({"error": "bitbucket_auth_failed", "message": "Bitbucket rejected the token. Check repo read permission."}), 401
            return jsonify({"error": "preflight_failed", "message": redact_secret(r.stderr[:300], bitbucket_token)}), 500
        # Store the user's token (Fernet-encrypted, per-user)
        _store_fetch_token(pid, bitbucket_token, uk=uk)

    # Add membership
    try:
        conn.execute(
            "INSERT OR REPLACE INTO project_members(project_id, user_key, joined_at) VALUES(?, ?, ?)",
            (pid, uk, datetime.now(timezone.utc).isoformat())
        )
        conn.commit()
    except Exception as e:
        return jsonify({"error": "join_failed", "message": str(e)[:200]}), 500

    # Load project into user's session
    _projects()[pid] = proj
    _vmsg("SHARE JOIN user=%s pid=%d", uk, pid)
    return jsonify({
        "status": "joined",
        "project_id": pid,
        "project_name": proj.get("name", ""),
        "git_url": git_url,
    })


@app.route("/projects/<int:pid>/status")
def project_status(pid):
    proj = _projects().get(pid)
    if not proj:
        return jsonify({"status": "not_found", "error": ""}), 200
    return jsonify({"id": pid, "status": proj["status"], "name": proj["name"],
                    "nodes": proj.get("nodes", 0), "edges": proj.get("edges", 0),
                    "error": proj.get("error", "")})


@app.route("/projects/<int:pid>/graph-data")
def project_graph_data(pid):
    proj = _projects().get(pid)
    if not proj:
        print(f"[GRAPH-DATA] project {pid} not found", flush=True)
        return jsonify({"graphify": None, "nodes": 0, "edges": 0}), 200
    gf = proj.get("graphify_data")
    print(f"[GRAPH-DATA] pid={pid} name={proj.get('name')} graphify_data={bool(gf)} nodes={proj.get('nodes')} edges={proj.get('edges')} crg_db={proj.get('crg_db_path')}", flush=True)
    result = {"id": pid, "name": proj["name"], "status": proj.get("status"),
              "nodes": proj.get("nodes", 0), "edges": proj.get("edges", 0)}
    if gf:
        result["graphify"] = gf
    crg_path = proj.get("crg_db_path")
    if crg_path and os.path.exists(crg_path):
        result["has_crg_db"] = True
        result["crg_db_size"] = os.path.getsize(crg_path)
    return jsonify(result)


@app.route("/projects/<int:pid>/crg-db")
def project_crg_db(pid):
    proj = _projects().get(pid)
    if not proj:
        return Response(b"", mimetype="application/octet-stream"), 200
    crg_path = proj.get("crg_db_path")
    if not crg_path or not os.path.exists(crg_path):
        return jsonify({"error": "no CRG DB available"}), 404
    return send_file(crg_path, as_attachment=False,
                     download_name=f"project-{pid}.db",
                     mimetype="application/octet-stream")


@app.route("/projects/<int:pid>/upload-data", methods=["POST"])
def project_upload_data(pid):
    """Accept graphify JSON or CRG SQLite DB upload for upload-type projects."""
    proj = _projects().get(pid)
    if not proj:
        return jsonify({"error": "project not found"}), 404
    if "graph_file" not in request.files:
        return jsonify({"error": "graph_file required"}), 400
    upload_type = request.form.get("type", "graphify")
    f = request.files["graph_file"]

    if upload_type == "graphify":
        try:
            raw = f.read()
            data = json.loads(raw)
        except Exception as e:
            return jsonify({"error": f"invalid JSON: {e}"}), 400
        if "nodes" not in data:
            return jsonify({"error": "graph JSON must contain 'nodes' key"}), 400
        proj["graphify_data"] = data
        proj["nodes"] = len(data.get("nodes", []))
        proj["edges"] = len(data.get("links", []))
        _vmsg("UPLOAD graphify pid=%d - nodes=%d edges=%d", pid, proj["nodes"], proj["edges"])

    elif upload_type == "crg":
        import sqlite3, tempfile
        tmp_dir = os.path.join(REPO_DIR, f"upload-{pid}")
        os.makedirs(tmp_dir, exist_ok=True)
        db_path = os.path.join(tmp_dir, "graph.db")
        f.save(db_path)
        try:
            conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
            cn = conn.execute("SELECT COUNT(*) FROM nodes").fetchone()[0]
            ce = conn.execute("SELECT COUNT(*) FROM edges").fetchone()[0]
            conn.close()
        except Exception as e:
            os.unlink(db_path)
            return jsonify({"error": f"invalid SQLite DB: {e}"}), 400
        proj["crg_db_path"] = db_path
        proj["crg_nodes"] = cn
        proj["nodes"] = max(proj.get("nodes", 0), cn)
        proj["edges"] = max(proj.get("edges", 0), ce)
        _vmsg("UPLOAD crg pid=%d - crg_nodes=%d crg_edges=%d", pid, cn, ce)

    else:
        return jsonify({"error": f"unknown type '{upload_type}'; expected 'graphify' or 'crg'"}), 400

    has_gf = bool(proj.get("graphify_data"))
    has_crg = bool(proj.get("crg_db_path"))
    if has_gf or has_crg:
        proj["status"] = "ready"
    _save_project(pid, proj)
    return jsonify({"id": pid, "status": proj["status"], "nodes": proj.get("nodes", 0),
                    "edges": proj.get("edges", 0), "has_graphify": has_gf, "has_crg": has_crg})


@app.route("/projects/<int:pid>/graph-html")
def project_graph_html(pid):
    """Serve graphify's graph.html with Intelligraph dark theme injected.
    Works for cloned repos (reads graphify-out/graph.html) AND uploads (generates HTML from graphify_data JSON)."""
    proj = _projects().get(pid)
    if not proj:
        app.logger.warning("graph-html: project %d not found", pid)
        return """<!DOCTYPE html><html><head><meta charset="utf-8"><style>body{background:rgba(0,0,0,0.8);color:#c9d1d9;font-family:system-ui,sans-serif;display:flex;align-items:center;justify-content:center;height:100vh;margin:0}p{text-align:center}</style></head><body><p>Project deleted or not found.<br>Select another project from the sidebar.</p></body></html>""", 200

    html = None
    repo_dir = proj.get("repo_dir")
    app.logger.info("graph-html: pid=%d repo_dir=%s graphify_data=%s graph_html_path=%s",
                    pid, repo_dir, bool(proj.get("graphify_data")), proj.get("graph_html_path"))

    # 1. Try relocated artifact (post-build cleanup)
    graph_html_path = proj.get("graph_html_path")
    if graph_html_path and os.path.exists(graph_html_path):
        try:
            with open(graph_html_path, "r", encoding="utf-8") as f:
                html = f.read()
            app.logger.info("graph-html: loaded from artifact path (%d bytes)", len(html))
        except Exception as e:
            app.logger.warning("graph-html: failed to read %s: %s", graph_html_path, e)

    # 2. Try cloned repo's pre-built graph.html (if repo_dir still alive)
    if not html and repo_dir:
        p = os.path.join(repo_dir, "graphify-out", "graph.html")
        if os.path.exists(p):
            try:
                with open(p, "r", encoding="utf-8") as f:
                    html = f.read()
                app.logger.info("graph-html: loaded from repo_dir graph.html (%d bytes)", len(html))
            except Exception as e:
                app.logger.warning("graph-html: failed to read %s: %s", p, e)

    # 3. Fallback: generate from graphify_data JSON
    if not html:
        cached = proj.get("graph_html_path")
        if cached and os.path.exists(cached):
            with open(cached, "r", encoding="utf-8") as f:
                html = f.read()
    if not html and proj.get("graphify_data"):
        try:
            import graphify
            import graphify.export as gf_export

            gf_data = proj["graphify_data"]
            G = graphify.build_from_json(gf_data)
            if G and G.number_of_nodes() > 0:
                community_labels = {}
                for c in (gf_data.get("communities") or []):
                    cid = c.get("id")
                    if cid is None:
                        cid = c.get("community_id")
                    if cid is not None:
                        community_labels[cid] = c.get("label") or c.get("name") or ""
                crg_labels = _enrich_community_labels(gf_data, proj.get("crg_db_path"))
                comms = {}
                for nid, ndata in G.nodes(data=True):
                    cid = ndata.get('community', 0)
                    if cid not in comms:
                        comms[cid] = []
                        if cid not in community_labels or not community_labels.get(cid):
                            community_labels[cid] = crg_labels.get(cid) or f"Community {cid}"
                    comms[cid].append(nid)
                tmp_path = f"{TEMP_DIR}/intelligraph-gf-html-{_user_key()}-{pid}.html"
                gf_export.to_html(G, comms, tmp_path, community_labels=community_labels, node_limit=VIZ_NODE_LIMIT)
                if os.path.exists(tmp_path):
                    proj["graph_html_path"] = tmp_path
                    with open(tmp_path, "r", encoding="utf-8") as f:
                        html = f.read()
                else:
                    app.logger.warning("Generated graph HTML not found at %s", tmp_path)
        except Exception as e:
            return f"""<!DOCTYPE html><html><head><meta charset="utf-8"><style>body{{background:rgba(0,0,0,0.8);color:#c9d1d9;font-family:system-ui,sans-serif;display:flex;align-items:center;justify-content:center;height:100vh;margin:0}}p{{text-align:center;max-width:400px;line-height:1.5}}code{{background:#21262d;padding:2px 6px;border-radius:4px;font-size:12px}}</style></head><body><p>Failed to generate graph HTML.<br><code>{str(e)[:200]}</code><br><br>Upload a pre-built <code>graph.html</code> instead.</p></body></html>""", 500

    if not html:
        return """<!DOCTYPE html><html><head><meta charset="utf-8"><style>body{background:rgba(0,0,0,0.8);color:#c9d1d9;font-family:system-ui,sans-serif;display:flex;align-items:center;justify-content:center;height:100vh;margin:0}p{text-align:center;max-width:400px;line-height:1.6}a{color:#5b7fff}code{background:#21262d;padding:2px 6px;border-radius:4px;font-size:12px}</style></head><body><p>No graph data available.<br>Go to <b>Upload</b> tab and upload:<br><code>graph.json</code> + <code>graph.db</code> + <code>graph.html</code></p></body></html>""", 404

    # Replace vis-network CDN with local copy for closed-network support
    html = html.replace(
        "https://unpkg.com/vis-network@9.1.6/standalone/umd/vis-network.min.js",
        "/static/vis-network.min.js"
    )

    # Inject Intelligraph dark theme CSS overrides
    THEME_OVERRIDES = """
<style id="intelligraph-theme">
/* ── Intelligraph theme overrides ── */
body {
    background: rgba(0,0,0,0.85) !important;
    color: #c9d1d9 !important;
    font-family: 'Space Grotesk', 'DM Sans', -apple-system, BlinkMacSystemFont, sans-serif !important;
    font-size: 13px !important;
}
#graph { position: relative !important; }
#graph canvas, #graph svg, #graph > div {
    background: rgba(0,0,0,0.8) !important;
}
/* ── Sidebar (graph internal nav) - restored ── */
#sidebar {
    background: rgba(0,0,0,0.85) !important;
    border-right: 1px solid #21262d !important;
    color: #c9d1d9 !important;
    font-family: 'Space Grotesk', 'DM Sans', sans-serif !important;
}
#sidebar h3 { color: #8b949e !important; font-family: 'Space Grotesk', 'DM Sans', sans-serif !important; }
#sidebar .neighbor-link { border-left-color: #30363d !important; }
#sidebar .neighbor-link:hover { background: #161b22 !important; }
#search {
    background: rgba(0,0,0,0.8) !important;
    border: 1px solid #30363d !important;
    color: #c9d1d9 !important;
    font-family: 'Space Grotesk', 'DM Sans', sans-serif !important;
}
#search:focus { border-color: #5b7fff !important; }
#search-results { background: #161b22 !important; border: 1px solid #30363d !important; }
#info-panel { color: #c9d1d9 !important; }
#info-content { color: #8b949e !important; }
#info-content .field b { color: #c9d1d9 !important; }
#info-content .field a { color: #5b7fff !important; }
#legend-wrap { border-top: 1px solid #21262d !important; }
#legend-wrap h3 { color: #8b949e !important; }
.legend-item:hover { background: #161b22 !important; }
.legend-cb, #select-all-cb { border-color: #30363d !important; background: rgba(0,0,0,0.8) !important; }
#stats { color: #8b949e !important; border-top: 1px solid #21262d !important; font-family: 'Space Grotesk', 'DM Sans', sans-serif !important; }
.legend-count { color: #8b949e !important; }
</style>

<script>
(function() {
  if (window.__intelligraphSidebar) return;
  window.__intelligraphSidebar = true;
  document.addEventListener('DOMContentLoaded', function() {
    // Theme: force Intelligraph backgrounds
    requestAnimationFrame(function() {
      document.body.style.setProperty("background", "radial-gradient(ellipse at 50% 0%, rgba(139,92,246,0.06), transparent 70%), rgba(0,0,0,0.85)", "important");
      var g = document.getElementById("graph");
      if (g) g.style.setProperty("background", "rgba(0,0,0,0.8)", "important");
      var c = document.querySelector("#graph canvas") || document.querySelector("#graph > div");
      if (c) c.style.setProperty("background", "rgba(0,0,0,0.8)", "important");
    });
  });
})();
</script>
"""
    # Inject Intelligraph dark theme CSS overrides
    # Find last </style> and inject overrides after it
    last_style = html.rfind('</style>')
    if last_style > 0:
        html = html[:last_style + 8] + THEME_OVERRIDES + html[last_style + 8:]
    else:
        html = html.replace('</head>', THEME_OVERRIDES + '\n</head>')

    # Google Fonts removed for offline support

    return html, 200, {"Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-cache, no-store, must-revalidate"}






@app.route("/api/v1/projects/<int:pid>/completions", methods=["POST"])
def project_completions(pid):
    """Stateless completion endpoint for n8n/external automation + web chat.

    Each call creates a fresh LLM request with fresh project context.
    No LLM conversation state is persisted between calls — callers pass
    conversation_history as input.

    Request:
        {
            "prompt": "Show me code",
            "conversation_history": [     # optional, last N messages for follow-up context
                {"role": "user", "content": "How does login work"},
                {"role": "assistant", "content": "Login is handled by..."}
            ],
            "include_context": true,       # default true; retrieve project context
            "llm_url": "...",              # optional, falls back to INTELLIGRAPH_LLM_URL env
            "llm_token": "...",            # optional, falls back to INTELLIGRAPH_LLM_TOKEN env
            "model": "Qwen/Qwen3.6-27B-FP8",   # optional, falls back to INTELLIGRAPH_LLM_MODEL env
            "max_tokens": 2048,            # optional, default 2048
            "resolution_pct": 100          # optional, 1-200, scales the evidence budget (100 = ~2,200 tokens)
        }

    Response:
        {
            "answer": "...",
            "sources": {                   # null if no context retrieved
                "context": "...",
                "files": ["src/map.py", ...],
                "context_stats": {}
            },
            "matched_nodes": [...],
            "model": "Qwen/Qwen3.6-27B-FP8",
            "session_mode": "stateless",
            "trace_id": "req_...",
            "context_used": true,
            "context_stats": {},
            "path_warnings": [],
            "usage": {}
        }
    """
    data = request.get_json(force=True) or {}
    prompt = (data.get("prompt") or "").strip()
    if not prompt:
        return jsonify({"error": "prompt required"}), 400

    proj = _projects().get(pid)
    if not proj:
        return jsonify({"error": "project not found", "intent": "planner", "context_used": False}), 404

    # Pre-compute Flask-context-dependent values while we still have the request context.
    # The generator runs after the request context is torn down, so we can't call
    # _user_key(), _get_auto_tuned_weight(), or _db_conn() inside it.
    uk = _user_key()
    conn = _db_conn()

    return Response(
        _stream_completions(pid, proj, data, prompt, uk=uk, conn=conn),
        mimetype="application/x-ndjson",
        headers={"X-Accel-Buffering": "no", "Cache-Control": "no-cache"},
    )


def _stream_completions(pid, proj, data, prompt, uk="", auto_weight=0.4, conn=None):
    """Generator that yields NDJSON progress events + final answer.

      {"type":"progress","step":"search","message":"Searching the code index..."}
      {"type":"answer","answer":"...","intent":"...",...}
      {"type":"error","step":"...","error":"..."}

    Context comes from the project's intelligraph index as a small evidence
    pack (see intelligraph/chat.py): the question's subject is located first,
    and only that code is sent, with a prompt that asks for a short, cited
    answer. `resolution_pct` scales the evidence budget (100 = 2,200 tokens).
    """
    def yield_progress(step, message):
        return json.dumps({"type": "progress", "step": step, "message": message}) + "\n"

    def yield_error(step, error, **extra):
        payload = {"type": "error", "step": step, "error": str(error)[:500]}
        payload.update(extra)
        return json.dumps(payload) + "\n"

    def waiting_for(fn, box, every=8.0):
        """Run `fn` in a thread and send a line every few seconds until it is done. A model can
        take a minute to answer; a proxy in front of the pod (OpenShift's router gives up after 30
        seconds of silence by default) would otherwise cut the connection in the middle."""
        def run():
            try:
                box["value"] = fn()
            except BaseException as e:      # handed to the caller below
                box["error"] = e
        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        while True:
            worker.join(every)
            if not worker.is_alive():
                break
            yield json.dumps({"type": "waiting"}) + "\n"
        if "error" in box:
            raise box.pop("error")

    import ig_bridge
    from intelligraph import chat as ig_chat
    from intelligraph import walk as ig_walk

    conversation_history = data.get("conversation_history") or []
    include_context = data.get("include_context")
    if include_context is None:
        include_context = True

    llm_url = (data.get("llm_url") or os.environ.get("INTELLIGRAPH_LLM_URL") or "").strip().rstrip("/")
    llm_token = data.get("llm_token") or os.environ.get("INTELLIGRAPH_LLM_TOKEN") or ""
    model = data.get("model") or os.environ.get("INTELLIGRAPH_LLM_MODEL") or "Qwen/Qwen3.6-27B-FP8"
    # the model's context window: evidence, history and the answer limit are all sized from it
    try:
        context = max(2048, min(int(data.get("context_tokens") or ig_chat.context_tokens()), 1_000_000))
    except (TypeError, ValueError):
        context = ig_chat.context_tokens()
    try:
        max_tokens = max(64, min(int(data.get("max_tokens") or 2048), 8192))
    except (TypeError, ValueError):
        max_tokens = 2048

    if not llm_url:
        yield yield_error("init", "llm_url required")
        return
    host = urlparse(llm_url).hostname
    if host not in ALLOWED_LLM_HOSTS:
        yield yield_error("init", "LLM provider not allowed")
        return
    extra_headers = {"HTTP-Referer": "https://localhost", "X-Title": "Intelligraph"} if host == "openrouter.ai" else {}
    llm = ig_chat.LLM(llm_url, model, key=llm_token, timeout=int(os.environ.get("INTELLIGRAPH_LLM_TIMEOUT", "120")),
                      verify_tls=LLM_SSL_VERIFY, headers=extra_headers)
    trace_id = f"req_{uuid.uuid4().hex[:12]}"

    evidence = None
    context_stats = {}
    retrieval_strategy = "none"
    eng = None
    if include_context:
        yield yield_progress("search", "Searching the code index...")
        try:
            pct = max(1, min(int(data.get("resolution_pct") or 100), 200))
            budget = max(300, min(int(ig_chat.evidence_budget(context) * pct / 100), 4400))
            eng = ig_bridge.engine_for(pid, proj, ARTIFACTS_DIR)
            if eng is None:
                context_stats = {"mode": "none", "reason": "project has no index yet - pull or rebuild it"}
            else:
                box = {}
                yield from waiting_for(lambda: ig_chat.gather(eng, prompt, llm, conversation_history,
                                                              budget_tokens=budget, context=context), box)
                evidence, planned = box["value"]
                retrieval_strategy = evidence.intent
                context_stats = {"mode": "evidence", "intent": evidence.intent, "tokens": evidence.tokens,
                                 "focus": evidence.focus[:6], "confident": evidence.confident,
                                 "context_window": context}
                if planned:
                    context_stats["planned_terms"] = planned
                if evidence.areas:          # the parts of the repository the model picked for a question that names no code
                    context_stats["areas"] = evidence.areas
        except Exception as e:
            app.logger.exception("evidence build failed for project %s", pid)
            context_stats = {"mode": "error", "error": str(e)[:200]}

    if evidence is None:
        evidence = ig_chat.Evidence("(no code index is available for this project)", 0, "none", confident=False)

    def describe(ev):
        return (ev.text if ev.tokens else "", sorted({x.split(":")[0] for x in ev.sources})[:40],
                [{"id": f, "label": f} for f in ev.focus[:8]])

    retrieved, retrieved_files, matched_nodes = describe(evidence)
    err_ctx = dict(intent=retrieval_strategy, context_used=bool(retrieved), context_stats=context_stats,
                   files=retrieved_files[:10], trace_id=trace_id)
    if eng is not None and evidence.tokens:
        # what the answer is being built from, for the UI to draw while the model writes
        try:
            walked = ig_walk.graph_walk(eng, evidence)
            if walked["nodes"]:
                yield json.dumps(dict(walked, type="trace")) + "\n"
        except Exception:
            app.logger.exception("graph walk failed for project %s", pid)
    try:
        yield yield_progress("llm", "Generating answer...")
        box = {}
        yield from waiting_for(lambda: ig_chat.respond(eng, prompt, evidence, llm, conversation_history,
                                                       max_tokens=max_tokens, context=context), box)
        res = box["value"]
        evidence = res["evidence"]
        retrieved, retrieved_files, matched_nodes = describe(evidence)
        context_stats["tokens"] = evidence.tokens
        if res["notes"]:
            context_stats["notes"] = res["notes"]
        answer = res["answer"]
        path_warnings = res["unverified_paths"] if retrieved else []

        context_tokens = evidence.tokens
        try:
            conn.execute(
                "INSERT INTO query_logs(id, project_id, user_key, prompt, intent, strategy, context_tokens, answer_tokens, retrieval_mode, trace_id, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (secrets.token_hex(12), pid, uk, prompt[:500], retrieval_strategy, "evidence",
                 context_tokens, len(answer) // 4, "evidence", trace_id, datetime.now(timezone.utc).isoformat())
            )
            conn.commit()
        except Exception:
            pass

        yield json.dumps({
            "type": "answer",
            "answer": answer,
            "intent": retrieval_strategy,
            "sources": {
                "context": retrieved,
                "files": retrieved_files,
                "context_stats": context_stats,
            } if retrieved else None,
            "matched_nodes": matched_nodes,
            "model": model,
            "trace_id": trace_id,
            "context_used": bool(retrieved),
            "context_stats": context_stats,
            "context_savings": {"context_tokens": context_tokens},
            "path_warnings": path_warnings,
            "assumed": list(getattr(evidence, "assumed", []) or []),
            "usage": res["usage"],
        }) + "\n"

    except ig_chat.LLMError as e:
        yield yield_error("llm", str(e), detail=e.detail, context_preview=retrieved[:500], **err_ctx)
    except Exception as e:
        yield yield_error("llm", str(e), context_preview=retrieved[:500], **err_ctx)


@app.route("/api/v1/projects/<int:pid>/evidence", methods=["POST"])
def project_evidence(pid):
    """The evidence pack a question would be answered from - no model call.
    Useful for checking retrieval, and for callers that bring their own model."""
    data = request.get_json(force=True) or {}
    prompt = (data.get("prompt") or "").strip()
    if not prompt:
        return jsonify({"error": "prompt required"}), 400
    proj = _projects().get(pid)
    if not proj:
        return jsonify({"error": "project not found"}), 404
    import ig_bridge
    ev = ig_bridge.evidence_for(pid, proj, ARTIFACTS_DIR, prompt, data.get("conversation_history") or [],
                                int(data.get("budget_tokens") or 2200))
    if ev is None:
        return jsonify({"error": "project has no index yet - pull or rebuild it"}), 409
    return jsonify({"evidence": ev.text, "tokens": ev.tokens, "intent": ev.intent, "focus": ev.focus,
                    "sources": ev.sources, "confident": ev.confident})


@app.route("/api/v1/projects/<int:pid>/docs", methods=["GET", "POST"])
def project_docs(pid):
    """Documentation for the project, generated from its index.

    GET, or POST {}: returns {"files": {"README.md": "...", "modules/<name>.md": "..."}, "report": {...}}.
    Descriptions a model wrote earlier are reused; nothing is sent to a model.

    POST {"write": true, "llm_url", "llm_token", "model", "context_tokens", "force"}: the model writes
    the descriptions of modules whose code changed since they were last written. The reply is a stream
    of NDJSON lines: {"type":"progress","done":3,"total":12,"label":"src/cart"} ... and finally
    {"type":"done","files":{...},"report":{...}} or {"type":"error","error":"..."}.
    """
    proj = _projects().get(pid)
    if not proj:
        return jsonify({"error": "project not found"}), 404
    import ig_bridge
    data = (request.get_json(silent=True) or {}) if request.method == "POST" else {}
    if not data.get("write"):
        files = ig_bridge.write_docs(pid, proj, ARTIFACTS_DIR)
        if not files:
            return jsonify({"error": "project has no index yet - pull or rebuild it"}), 409
        return jsonify({"files": files, "count": len(files), "report": files.report})

    from intelligraph import chat as ig_chat
    llm_url = (data.get("llm_url") or os.environ.get("INTELLIGRAPH_LLM_URL") or "").strip().rstrip("/")
    model = data.get("model") or os.environ.get("INTELLIGRAPH_LLM_MODEL") or ""
    if not llm_url or not model:
        return jsonify({"error": "choose a model in Settings first (llm_url and model are required)"}), 400
    if urlparse(llm_url).hostname not in ALLOWED_LLM_HOSTS:
        return jsonify({"error": "LLM provider not allowed"}), 403
    if ig_bridge.engine_for(pid, proj, ARTIFACTS_DIR) is None:
        return jsonify({"error": "project has no index yet - pull or rebuild it"}), 409
    llm = ig_chat.LLM(llm_url, model, key=data.get("llm_token") or os.environ.get("INTELLIGRAPH_LLM_TOKEN") or "",
                      timeout=int(os.environ.get("INTELLIGRAPH_LLM_TIMEOUT", "120")), verify_tls=LLM_SSL_VERIFY)
    try:
        ctx = max(2048, min(int(data.get("context_tokens") or ig_chat.context_tokens()), 1_000_000))
    except (TypeError, ValueError):
        ctx = ig_chat.context_tokens()
    force = bool(data.get("force"))

    def stream():
        import queue
        import threading
        q: queue.Queue = queue.Queue()

        def work():
            try:
                files = ig_bridge.write_docs(
                    pid, proj, ARTIFACTS_DIR, llm=llm, context_tokens=ctx, force=force,
                    progress=lambda done, total, label: q.put(
                        {"type": "progress", "done": done, "total": total, "label": label}))
                q.put({"type": "done", "files": files, "count": len(files), "report": files.report})
            except Exception as e:
                app.logger.exception("docs generation failed for project %s", pid)
                q.put({"type": "error", "error": str(e)[:500]})

        threading.Thread(target=work, daemon=True).start()
        while True:
            try:
                msg = q.get(timeout=15)
            except queue.Empty:
                yield json.dumps({"type": "waiting"}) + "\n"      # keeps proxies from closing the stream
                continue
            yield json.dumps(msg) + "\n"
            if msg["type"] in ("done", "error"):
                return

    return Response(stream(), mimetype="application/x-ndjson",
                    headers={"X-Accel-Buffering": "no", "Cache-Control": "no-cache"})


@app.route("/api/v1/projects/<int:pid>/conversations", methods=["GET"])
def get_conversations(pid):
    """Load all conversations for a project from SQLite."""
    uk = _user_key()
    try:
        conn = _db_conn()
        rows = conn.execute(
            "SELECT data FROM conversations WHERE project_id = ? AND user_key = ? ORDER BY created_at DESC",
            (pid, uk)
        ).fetchall()
        convs = [json.loads(r["data"]) for r in rows]
        return jsonify(convs)
    except Exception as e:
        app.logger.warning("Failed to load conversations: %s", e)
        return jsonify([])


@app.route("/api/v1/projects/<int:pid>/conversations", methods=["PUT"])
def save_conversations(pid):
    """Save full conversation list for a project (replace all)."""
    uk = _user_key()
    convs = request.get_json(force=True) or []
    if not isinstance(convs, list):
        return jsonify({"error": "expected array"}), 400
    try:
        conn = _db_conn()
        conn.execute("DELETE FROM conversations WHERE project_id = ? AND user_key = ?", (pid, uk))
        now = datetime.now(timezone.utc).isoformat()
        for c in convs[:50]:
            cid = c.get("id") or secrets.token_hex(8)
            conn.execute(
                "INSERT OR REPLACE INTO conversations(id, project_id, user_key, data, created_at, updated_at) VALUES(?, ?, ?, ?, ?, ?)",
                (cid, pid, uk, json.dumps(c), c.get("createdAt", now), now)
            )
        conn.commit()
        return jsonify({"status": "ok", "count": len(convs)})
    except Exception as e:
        app.logger.warning("Failed to save conversations: %s", e)
        return jsonify({"error": str(e)}), 500


@app.route("/api/v1/projects/<int:pid>/conversations/<conv_id>", methods=["DELETE"])
def delete_conversation(pid, conv_id):
    """Delete a single conversation from SQLite."""
    uk = _user_key()
    try:
        conn = _db_conn()
        conn.execute(
            "DELETE FROM conversations WHERE id = ? AND project_id = ? AND user_key = ?",
            (conv_id, pid, uk)
        )
        conn.commit()
        return jsonify({"status": "ok"})
    except Exception as e:
        app.logger.warning("Failed to delete conversation: %s", e)
        return jsonify({"error": str(e)}), 500


# ── Beta telemetry: feedback + query logs ────────────────────────

@app.route("/api/v1/projects/<int:pid>/feedback", methods=["POST"])
def submit_feedback(pid):
    """Submit feedback (thumbs up/down + optional comment) for a response.
    Stored with the trace id so answers can be reviewed against their evidence."""
    uk = _user_key()
    data = request.get_json(force=True) or {}
    trace_id = data.get("trace_id", "")
    rating = int(data.get("rating", 0))  # 1 = up, -1 = down, 0 = neutral
    comment = (data.get("comment") or "").strip()[:1000]
    if not trace_id:
        return jsonify({"error": "trace_id required"}), 400
    try:
        conn = _db_conn()
        fb_id = secrets.token_hex(12)
        conn.execute(
            "INSERT INTO feedback(id, project_id, user_key, trace_id, rating, comment, created_at) VALUES(?, ?, ?, ?, ?, ?, ?)",
            (fb_id, pid, uk, trace_id, rating, comment, datetime.now(timezone.utc).isoformat())
        )
        conn.commit()
        return jsonify({"status": "ok"})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/v1/projects/<int:pid>/query-logs", methods=["GET"])
def get_query_logs(pid):
    """Get query logs for analytics (beta telemetry dashboard)."""
    uk = _user_key()
    try:
        conn = _db_conn()
        rows = conn.execute(
            "SELECT prompt, intent, strategy, context_tokens, answer_tokens, retrieval_mode, trace_id, created_at "
            "FROM query_logs WHERE project_id = ? AND user_key = ? ORDER BY created_at DESC LIMIT 200",
            (pid, uk)
        ).fetchall()
        logs = [dict(r) for r in rows]
        # Aggregate stats
        total = len(logs)
        lightweight_count = sum(1 for l in logs if l["retrieval_mode"] == "lightweight")
        avg_context = sum(l["context_tokens"] or 0 for l in logs) / total if total else 0
        avg_answer = sum(l["answer_tokens"] or 0 for l in logs) / total if total else 0
        from collections import defaultdict
        intent_counts = defaultdict(int)
        for l in logs:
            intent_counts[l["intent"] or "unknown"] += 1
        return jsonify({
            "logs": logs,
            "stats": {
                "total_queries": total,
                "lightweight_queries": lightweight_count,
                "heavy_queries": total - lightweight_count,
                "avg_context_tokens": round(avg_context),
                "avg_answer_tokens": round(avg_answer),
                "intent_distribution": dict(intent_counts),
            }
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/")
def index():
    react_dist = os.path.join(os.path.dirname(__file__), "..", "dist")
    react_index = os.path.join(react_dist, "index.html")
    if os.path.isfile(react_index):
        return send_file(react_index)
    return jsonify({"error": "Frontend build (dist/) not found. Build with npm run build."}), 503


@app.route("/assets/<path:filename>")
def serve_react_assets(filename):
    react_dist = os.path.join(os.path.dirname(__file__), "..", "dist", "assets")
    return send_from_directory(react_dist, filename)


@app.route("/status")
def status():
    pid = request.args.get("project_id", type=int)
    proj = _projects().get(pid) if pid else None
    from build_queue import build_queue
    return jsonify({
        "sso_configured": bool(SSO_ISSUER),
        "site_url": SITE_URL,
        "downloads": {"intelligraph": "/download/intelligraph", "agent": "/download/agent"},
        "default_llm_url": os.environ.get("INTELLIGRAPH_LLM_URL", ""),
        "default_llm_model": os.environ.get("INTELLIGRAPH_LLM_MODEL", ""),
        "project": proj,
        "projects": list(_projects().keys()),
        "build_queue_depth": build_queue.depth,
    })

@app.route("/diagnostics")
def diagnostics():
    """Check critical dependencies for clone pipeline."""
    import shutil
    result = {"status": {}, "errors": []}

    # Git
    git_path = shutil.which("git")
    result["status"]["git"] = git_path or "NOT FOUND"

    # graphify CLI
    g_path = shutil.which("graphify")
    result["status"]["graphify_cli"] = g_path or "NOT FOUND"

    # code-review-graph CLI
    c_path = shutil.which("code-review-graph")
    result["status"]["code_review_graph_cli"] = c_path or "NOT FOUND"

    # Python imports
    for mod in ["graphify", "code_review_graph", "bb_auth", "nx_adapter", "ig_bridge"]:
        try:
            __import__(mod)
            result["status"][f"import_{mod}"] = "ok"
        except Exception as e:
            result["status"][f"import_{mod}"] = f"FAILED: {str(e)[:100]}"
            result["errors"].append(f"Import {mod} failed: {e}")

    # pip list (truncated to relevant packages)
    try:
        r = subprocess.run(["pip", "list", "--format=columns"], capture_output=True, text=True, timeout=10)
        relevant = [l for l in r.stdout.split("\n") if any(x in l.lower() for x in ["graphify", "code-review", "tree-sitter", "flask", "requests"])]
        result["pip_packages"] = relevant
    except Exception as e:
        result["pip_packages"] = [f"pip list failed: {e}"]

    # Data directories
    result["status"]["repo_dir"] = REPO_DIR
    result["status"]["repo_dir_exists"] = os.path.exists(REPO_DIR)
    result["status"]["temp_dir"] = TEMP_DIR
    result["status"]["temp_dir_exists"] = os.path.exists(TEMP_DIR)
    result["status"]["artifacts_dir"] = ARTIFACTS_DIR
    result["status"]["artifacts_dir_exists"] = os.path.exists(ARTIFACTS_DIR)

    result["healthy"] = len(result["errors"]) == 0
    return jsonify(result)


# ── Entry point ──────────────────────────────────────────────────

if __name__ == "__main__":
    import argparse
    p = argparse.ArgumentParser()
    p.add_argument("--port", type=int, default=5050)
    p.add_argument("--host", default="0.0.0.0")
    p.add_argument("--sso-issuer")
    p.add_argument("--sso-client-id")
    p.add_argument("--sso-client-secret")
    args = p.parse_args()

    if args.sso_issuer:
        SSO_ISSUER = args.sso_issuer
        SSO_CLIENT_ID = args.sso_client_id or ""
        SSO_CLIENT_SECRET = args.sso_client_secret or ""
        fetch_sso_config()

    # (_projects_ref wired at module level above)

    _cleanup_orphans()

    def _stop(_signum, _frame):
        """`docker stop` / a pod being replaced. As the container's first process the server gets
        no default handling of the signal, and would be killed only after the grace period."""
        try:
            if _db is not None:
                _db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except Exception:
            pass
        os._exit(0)

    import signal
    signal.signal(signal.SIGTERM, _stop)

    print(f"Network:   {NETWORK_MODE} (SSL verify={'on' if LLM_SSL_VERIFY else 'off'}, git SSL={'on' if GIT_SSL_VERIFY else 'off'})")
    print(f"LLM hosts: {ALLOWED_LLM_HOSTS}")
    print(f"SSO:       {'configured' if SSO_ISSUER else 'disabled'}{' (PKCE)' if SSO_ISSUER and not SSO_CLIENT_SECRET else ''}")
    print(f"Downloads: /download/intelligraph")
    print(f"LLM relay: /llm/ask")
    print(f"Server:    http://{args.host}:{args.port}")
    app.run(host=args.host, port=args.port, debug=False, threaded=True)