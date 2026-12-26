"""Graph layers, snapshot indexes, pod sync, chat evidence, the model client and docs."""
import http.server
import io
import json
import os
import re
import shutil
import sqlite3
import subprocess
import threading
import zipfile

import pytest

from intelligraph import chat, docs, layers
from intelligraph.index import Index
from intelligraph.query import Engine
from intelligraph.sync import sync_from_pod
from intelligraph.textutil import est_tokens
from intelligraph.workspace import Workspace, index_path

from conftest import write_tree


def build(root, **kw):
    idx = Index(root, index_path(root), **kw)
    idx.build()
    return idx


# ── layers ───────────────────────────────────────────────────────────
GO_REPO = {
    "README.md": "# Billing\n\nInvoices and payments.\n",
    "web/app.ts": "export function start() { return 1 }\n",
    "svc/handler.go": """
        package svc

        func HandleInvoice(id string) error {
            return chargeCard(id)
        }

        func chargeCard(id string) error {
            return nil
        }
    """,
    "svc/store.go": """
        package svc

        type InvoiceStore struct{}

        func (s *InvoiceStore) Save(id string) error {
            return HandleInvoice(id)
        }
    """,
}


def make_crg_db(path, recorded_root):
    """A code-review-graph database as another machine would have written it."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    c = sqlite3.connect(path)
    c.executescript("""
        CREATE TABLE metadata(key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE nodes(id INTEGER PRIMARY KEY, kind TEXT, name TEXT, qualified_name TEXT, file_path TEXT,
                           line_start INT, line_end INT, parent_name TEXT, signature TEXT, docstring TEXT,
                           params TEXT, return_type TEXT, is_test INT);
        CREATE TABLE edges(id INTEGER PRIMARY KEY, kind TEXT, source_qualified TEXT, target_qualified TEXT,
                           file_path TEXT, line INT, extra TEXT);
        CREATE TABLE flows(id INTEGER PRIMARY KEY, name TEXT, path_json TEXT, criticality REAL, file_count INT);
    """)
    h, s, w = f"{recorded_root}/svc/handler.go", f"{recorded_root}/svc/store.go", f"{recorded_root}/web/app.ts"
    nodes = [
        (1, "File", h, h, h, 1, 9, None, None, None, None, None, 0),
        (2, "Function", "HandleInvoice", f"{h}::HandleInvoice", h, 3, 5, None, None, "Handles one invoice.", "(id string)", "error", 0),
        (3, "Function", "chargeCard", f"{h}::chargeCard", h, 7, 9, None, None, None, "(id string)", "error", 0),
        (4, "Struct", "InvoiceStore", f"{s}::InvoiceStore", s, 3, 3, None, None, None, None, None, 0),
        (5, "Function", "Save", f"{s}::InvoiceStore.Save", s, 5, 7, "InvoiceStore", None, None, "(id string)", "error", 0),
        (6, "Function", "start", f"{w}::start", w, 1, 1, None, None, None, "()", None, 0),
    ]
    c.executemany("INSERT INTO nodes VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", nodes)
    c.executemany("INSERT INTO edges(kind, source_qualified, target_qualified, file_path, line, extra) VALUES(?,?,?,?,?,?)", [
        ("CALLS", f"{h}::HandleInvoice", f"{h}::chargeCard", h, 4, "{}"),
        ("CALLS", f"{s}::InvoiceStore.Save", f"{h}::HandleInvoice", s, 6, "{}"),
    ])
    c.execute("INSERT INTO flows(name, path_json, criticality, file_count) VALUES('save', '[5, 2, 3]', 0.9, 2)")
    c.execute("INSERT INTO metadata VALUES('repo_root', ?)", (recorded_root,))
    c.commit()
    c.close()


def test_crg_layer_adds_languages_the_scanners_do_not_cover(tmp_path):
    root = write_tree(tmp_path / "billing", GO_REPO)
    make_crg_db(os.path.join(root, ".code-review-graph", "graph.db"), "C:/ci/build/billing")   # recorded elsewhere
    idx = build(root)
    assert layers.ingest_all(idx) == "scan+crg"
    eng = Engine([idx])
    out = eng.find("HandleInvoice")
    assert "svc/handler.go:3" in out
    assert "C:/ci" not in out, "paths recorded on another machine are mapped onto this checkout"
    use = eng.usages("HandleInvoice")
    assert "svc/store.go" in use and "Save" in use
    assert "chargeCard" in eng.trace("HandleInvoice")
    body = eng.show("chargeCard")
    assert "func chargeCard" in body
    assert "Save → HandleInvoice → chargeCard" in eng.map("")
    # the scanner stays the source of truth for the languages it covers
    n = idx.conn().execute("SELECT COUNT(*) FROM symbols WHERE name='start'").fetchone()[0]
    assert n == 1


def test_crg_layer_is_removed_when_the_graph_goes_away(tmp_path):
    root = write_tree(tmp_path / "billing", GO_REPO)
    db = os.path.join(root, ".code-review-graph", "graph.db")
    make_crg_db(db, root)
    idx = build(root)
    layers.ingest_all(idx)
    os.remove(db)
    assert layers.ingest_all(idx) == "scan"
    assert "no match" in Engine([idx]).find("chargeCard").lower() or "nothing" in Engine([idx]).find("chargeCard").lower()


def test_not_a_crg_database_is_reported_not_fatal(tmp_path):
    root = write_tree(tmp_path / "billing", GO_REPO)
    os.makedirs(os.path.join(root, ".code-review-graph"))
    with open(os.path.join(root, ".code-review-graph", "graph.db"), "wb") as f:
        f.write(b"this is not sqlite")
    idx = build(root)
    layers.ingest_all(idx)
    assert "error" in (idx.meta("crg_stats") or "")
    assert "web/app.ts" in Engine([idx]).find("start")


def test_graphify_layer_adds_named_areas_only(tmp_path):
    root = write_tree(tmp_path / "billing", GO_REPO)
    out = os.path.join(root, "graphify-out")
    os.makedirs(out)
    nodes = [{"id": f"n{i}", "label": f"thing{i}", "file_type": "code", "source_file": "svc/handler.go", "community": 0}
             for i in range(4)]
    nodes += [{"id": f"m{i}", "label": f"other{i}", "file_type": "code", "source_file": "web/app.ts", "community": 1}
              for i in range(4)]
    with open(os.path.join(out, "graph.json"), "w") as f:
        json.dump({"nodes": nodes, "links": []}, f)
    with open(os.path.join(out, ".graphify_labels.json"), "w") as f:
        json.dump({"0": "Invoice handling", "1": "Community 1"}, f)
    idx = build(root)
    assert layers.ingest_all(idx) == "scan+graphify"
    text = Engine([idx]).map("")
    assert "Invoice handling" in text
    assert "Community 1" not in text


# ── snapshot indexes and pod sync ────────────────────────────────────
def test_snapshot_index_answers_after_the_checkout_is_deleted(tmp_path, shapes_repo):
    db = str(tmp_path / "snap" / "shapes.db")
    idx = Index(shapes_repo, db, name="shapes", snapshot=True)
    idx.build(full=True)
    idx.close()
    shutil.rmtree(shapes_repo)
    eng = Engine([Index(shapes_repo, db, name="shapes")])
    assert "export enum ShapeKind" in eng.show("ShapeKind")
    assert "geometry.ts" in eng.usages("ShapeKind")


def _zip_bytes(members: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return buf.getvalue()


class _Pod(http.server.BaseHTTPRequestHandler):
    payload = b""
    token = ""
    seen = []

    def do_GET(self):
        type(self).seen.append((self.path, self.headers.get("X-MCP-Token")))
        if type(self).token and self.headers.get("X-MCP-Token") != type(self).token:
            self.send_response(401); self.end_headers(); self.wfile.write(b'{"error": "unauthorized"}')
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(type(self).payload)))
        self.end_headers()
        self.wfile.write(type(self).payload)

    def log_message(self, *a):
        pass


@pytest.fixture
def http_server():
    servers = []

    def start(handler):
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        servers.append(srv)
        return f"http://127.0.0.1:{srv.server_address[1]}"

    yield start
    for s in servers:
        s.shutdown()
        s.server_close()


def test_sync_downloads_a_snapshot_and_connects_it(tmp_path, shapes_repo, editor_repo, http_server):
    # the "pod" indexed the shapes library; this machine only has the editor checked out
    db = str(tmp_path / "pod" / "intelligraph.db")
    idx = Index(shapes_repo, db, name="shapes", snapshot=True)
    idx.build(full=True)
    idx.close()
    with open(db, "rb") as f:
        _Pod.payload = _zip_bytes({"intelligraph.db": f.read(), "metadata.json": json.dumps({"project_name": "shapes lib"})})
    _Pod.token, _Pod.seen = "s3cret", []
    shutil.rmtree(shapes_repo)
    url = http_server(_Pod)

    with pytest.raises(RuntimeError, match="401"):
        sync_from_pod(editor_repo, url, 7, token="wrong")
    info = sync_from_pod(editor_repo, url, 7, token="s3cret")
    assert _Pod.seen[-1] == ("/projects/7/sync", "s3cret")
    assert os.path.isfile(info["snapshot"]) and info["project"] == "shapes-lib"
    cfg = json.load(open(os.path.join(editor_repo, ".intelligraph.json")))
    assert len(cfg["snapshots"]) == 1
    sync_from_pod(editor_repo, url, 7, token="s3cret")            # again: not listed twice
    assert len(json.load(open(os.path.join(editor_repo, ".intelligraph.json")))["snapshots"]) == 1

    ws = Workspace(editor_repo)
    ws.build()
    assert [i.name for i in ws.indexes] == ["editor", "shapes-lib"]
    listing = ws.engine.map("")
    assert "shapes-lib" in listing and "snapshot" in listing
    hit = ws.engine.find("SHAPE_LABELS")
    assert "snapshot://shapes-lib/src/kinds.ts" in hit
    # the path the tool printed can be handed straight back to show
    assert "Record<ShapeKind, string>" in ws.engine.show("snapshot://shapes-lib/src/kinds.ts")
    # and a second build pass must not wipe a snapshot that has no checkout
    ws.build()
    assert "export enum ShapeKind" in ws.engine.show("ShapeKind")


def test_sync_reports_unreachable_pod_and_bad_archives(tmp_path, editor_repo, http_server):
    with pytest.raises(RuntimeError, match="cannot reach"):
        sync_from_pod(editor_repo, "http://127.0.0.1:9", 1)
    _Pod.payload, _Pod.token = b"<html>login</html>", ""
    with pytest.raises(RuntimeError, match="zip"):
        sync_from_pod(editor_repo, http_server(_Pod), 1)


def test_missing_snapshot_is_listed_not_fatal(editor_repo):
    with open(os.path.join(editor_repo, ".intelligraph.json"), "w") as f:
        json.dump({"snapshots": ["~/nope/gone.db"]}, f)
    ws = Workspace(editor_repo)
    ws.build()
    assert len(ws.indexes) == 1 and "missing" in ws.status()


# ── chat evidence ────────────────────────────────────────────────────
@pytest.fixture
def two_repo_engine(shapes_repo, editor_repo):
    ws = Workspace(editor_repo, extra_repos=[shapes_repo])
    ws.build()
    return ws.engine


def test_evidence_for_a_usage_question_is_small_and_on_topic(two_repo_engine):
    ev = chat.build_evidence(two_repo_engine, "what would break if I add a value to ShapeKind?")
    assert ev.intent == "usages" and ev.confident
    assert "ShapeKind" in ev.focus[0]
    assert "kinds.ts" in ev.text and "Record<ShapeKind" in ev.text
    assert ev.tokens <= 2200 and ev.tokens == est_tokens(ev.text)
    assert ev.sources, "evidence lists the locations it quoted"


def test_evidence_respects_the_budget(two_repo_engine):
    small = chat.build_evidence(two_repo_engine, "explain ShapeKind and area and SHAPE_LABELS", budget_tokens=300)
    assert small.tokens <= 330


def test_follow_up_question_inherits_the_subject(two_repo_engine):
    history = [{"role": "user", "content": "where is ShapeKind defined?"},
               {"role": "assistant", "content": "In src/kinds.ts:2."}]
    ev = chat.build_evidence(two_repo_engine, "and who uses it?", history)
    assert any("ShapeKind" in f for f in ev.focus)


WRAPPER_REPO = {
    "src/persist.ts": """
        const persistImpl = (config, options) => (set, get) => {
          const storage = options.storage
          const save = () => storage.setItem(options.name, JSON.stringify(get()))
          return config((...args) => { set(...args); save() }, get)
        }

        export const persist = persistImpl as unknown as Persist
    """,
    "src/app.ts": """
        import { persist } from './persist'
        export const store = persist(() => ({ count: 0 }), { name: 'app' })
    """,
}


def test_plain_word_that_is_an_exported_symbol_anchors_the_question(tmp_path):
    ws = Workspace(write_tree(tmp_path / "w", WRAPPER_REPO))
    ws.build()
    engine = ws.engine
    ev = chat.build_evidence(engine, "how does the persist middleware save state?")
    assert ev.confident
    assert ev.focus[0] == "persist"
    # the exported name is a one-line alias: the pack must carry the implementation it wraps
    assert "persistImpl" in ev.focus
    assert "storage.setItem" in ev.text
    assert ev.tokens < 700


def test_question_about_nothing_in_the_code_is_not_confident(two_repo_engine):
    ev = chat.build_evidence(two_repo_engine, "how do we deploy to kubernetes?")
    assert not ev.confident
    msgs = chat.build_messages("how do we deploy to kubernetes?", ev)
    assert msgs[0]["role"] == "system" and "EVIDENCE" in msgs[-1]["content"]


def test_overview_question_uses_the_map(two_repo_engine):
    ev = chat.build_evidence(two_repo_engine, "give me an overview of this project")
    assert ev.intent == "overview" and ev.tokens > 0


def test_citation_check_flags_paths_that_are_not_in_the_evidence(two_repo_engine):
    ev = chat.build_evidence(two_repo_engine, "what uses ShapeKind?")
    good = ev.sources[0].split(":")[0]
    assert chat.check_citations(f"See `{good}`.", ev) == []
    assert chat.check_citations("It lives in src/made/up/file.ts:12.", ev) == ["src/made/up/file.ts"]


# ── model client ─────────────────────────────────────────────────────
class _Model(http.server.BaseHTTPRequestHandler):
    requests_seen = []
    replies = []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        type(self).requests_seen.append((self.path, self.headers.get("Authorization"), body))
        if body.get("stream"):
            self.send_response(200); self.send_header("Content-Type", "text/event-stream"); self.end_headers()
            for piece in ("Hel", "lo"):
                self.wfile.write(b"data: " + json.dumps({"choices": [{"delta": {"content": piece}}]}).encode() + b"\n\n")
            self.wfile.write(b"data: [DONE]\n\n")
            return
        text = type(self).replies.pop(0) if type(self).replies else "ok"
        data = json.dumps({"choices": [{"message": {"content": text}}]}).encode()
        self.send_response(200); self.send_header("Content-Length", str(len(data))); self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


def test_model_client_speaks_the_openai_chat_protocol(http_server):
    _Model.requests_seen, _Model.replies = [], ["<think>hmm</think>The answer."]
    llm = chat.LLM(http_server(_Model) + "/v1", "qwen-test", key="k1")
    assert chat.strip_reasoning(llm.complete([{"role": "user", "content": "hi"}])) == "The answer."
    path, auth, body = _Model.requests_seen[0]
    assert path == "/v1/chat/completions" and auth == "Bearer k1"
    assert body["model"] == "qwen-test" and body["stream"] is False
    assert "".join(llm.stream([{"role": "user", "content": "hi"}])) == "Hello"


def test_answer_plans_once_for_vague_questions_and_checks_citations(two_repo_engine, http_server):
    _Model.requests_seen = []
    _Model.replies = ["KIND: explain\nNAMES: ShapeKind\nSEARCH: area", "ShapeKind is an enum (src/imaginary.ts:3)."]
    llm = chat.LLM(http_server(_Model), "m")
    res = chat.answer(two_repo_engine, "how are the drawable figure categories modelled?", llm)
    assert res["planned_terms"] == ["ShapeKind", "area"]
    assert any("ShapeKind" in f for f in res["focus"])
    assert "not verified against the index: src/imaginary.ts" in res["answer"]
    assert len(_Model.requests_seen) == 2
    system = _Model.requests_seen[1][2]["messages"][0]["content"]
    assert est_tokens(system) < 330, "the standing prompt stays small"


def test_answer_makes_a_single_call_when_the_subject_is_clear(two_repo_engine, http_server):
    _Model.requests_seen, _Model.replies = [], ["Defined in src/kinds.ts."]
    res = chat.answer(two_repo_engine, "where is ShapeKind defined?", chat.LLM(http_server(_Model), "m"))
    assert len(_Model.requests_seen) == 1 and res["planned_terms"] == []
    assert res["evidence_tokens"] < 1200


# ── docs ─────────────────────────────────────────────────────────────
def test_docs_are_generated_from_the_index(tmp_path, py_repo):
    with open(os.path.join(py_repo, "README.md"), "w") as f:
        f.write("# Shop\n\n[![build](https://ci.example/badge.svg)](x)\n\nA tiny shop that sells tea and applies tax at checkout.\n")
    idx = build(py_repo)
    out = str(tmp_path / "site")
    files = docs.generate(idx, out)
    names = {os.path.relpath(f, out).replace(os.sep, "/") for f in files}
    assert "README.md" in names and any(n.startswith("modules/") for n in names)
    readme = open(os.path.join(out, "README.md"), encoding="utf-8").read()
    assert "A tiny shop that sells tea" in readme and "badge" not in readme
    for n in names - {"README.md"}:
        assert f"({n})" in readme, "every module page is linked from the overview"
    pages = "".join(open(os.path.join(out, n), encoding="utf-8").read() for n in names)
    assert "Cart" in pages and "total_price" in pages


def test_docs_can_use_a_model_for_module_summaries(tmp_path, py_repo, http_server):
    _Model.requests_seen, _Model.replies = [], ["Handles carts and pricing."] * 20
    idx = build(py_repo)
    files = docs.generate(idx, str(tmp_path / "site"), llm=chat.LLM(http_server(_Model), "m"))
    text = "".join(open(f, encoding="utf-8").read() for f in files)
    assert "Handles carts and pricing." in text
    calls = len(_Model.requests_seen)
    assert calls >= 1
    docs.generate(idx, str(tmp_path / "site"), llm=chat.LLM(http_server(_Model), "m"))
    assert len(_Model.requests_seen) == calls, "descriptions are cached next to the pages, not regenerated"


# ── branches: what an index reflects, and keeping snapshots current ──
def _git(repo, *args):
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.com")
    return subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, env=env, check=True).stdout.strip()


def test_index_knows_its_branch_and_follows_a_switch(tmp_path):
    from intelligraph.index import git_head
    repo = write_tree(tmp_path / "app", {"src/a.ts": "export function onMain() { return 1 }\n"})
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", "-A"); _git(repo, "commit", "-qm", "one")
    ws = Workspace(repo)
    ws.build()
    idx = ws.indexes[0]
    sha = _git(repo, "rev-parse", "HEAD")
    assert git_head(repo) == {"branch": "main", "commit": sha}
    assert idx.revision() == f"main @ {sha[:7]}" and f"(main @ {sha[:7]})" in ws.status()

    _git(repo, "checkout", "-qb", "feature/login")
    write_tree(tmp_path / "app", {"src/b.ts": "export function onFeature() { return 2 }\n"})
    _git(repo, "add", "-A"); _git(repo, "commit", "-qm", "two")
    ws.build()
    assert idx.revision().startswith("feature/login @ ") and "onFeature" in ws.engine.find("onFeature")
    _git(repo, "checkout", "-q", "main")
    ws.build()
    assert idx.revision() == f"main @ {sha[:7]}"
    assert "no match" in ws.engine.find("onFeature").lower() or "onFeature (" not in ws.engine.find("onFeature")
    _git(repo, "pack-refs", "--all")                    # refs move into packed-refs after gc
    assert git_head(repo)["commit"] == sha
    _git(repo, "checkout", "-q", "--detach")
    assert git_head(repo) == {"branch": "", "commit": sha}
    assert git_head(str(tmp_path)) == {}


def test_sync_without_arguments_refreshes_earlier_downloads(tmp_path, shapes_repo, editor_repo, http_server, capsys):
    from intelligraph import cli
    _git(shapes_repo, "init", "-q", "-b", "release/2.x")
    _git(shapes_repo, "add", "-A"); _git(shapes_repo, "commit", "-qm", "one")
    db = str(tmp_path / "pod" / "intelligraph.db")

    def publish():
        idx = Index(shapes_repo, db, name="shapes", snapshot=True)
        idx.build(full=True)
        idx.close()
        with open(db, "rb") as f:
            _Pod.payload = _zip_bytes({"intelligraph.db": f.read(),
                                       "metadata.json": json.dumps({"project_name": "shapes"})})

    publish()
    _Pod.token, _Pod.seen = "", []
    url = http_server(_Pod)
    assert cli.main(["sync", "--cwd", editor_repo]) == 1            # nothing downloaded yet
    assert "nothing to refresh" in capsys.readouterr().out
    assert cli.main(["sync", "--cwd", editor_repo, "--pod", url, "--project", "7"]) == 0
    out = capsys.readouterr().out
    assert "snapshot of shapes (release/2.x @ " in out
    cfg = json.load(open(os.path.join(editor_repo, ".intelligraph.json")))
    assert cfg["snapshots"] == [{"path": cfg["snapshots"][0]["path"], "pod": url, "project": "7"}]
    assert "token" not in json.dumps(cfg)

    ws = Workspace(editor_repo)
    ws.build()
    assert "snapshot of release/2.x @ " in ws.engine.map("shapes") or "snapshot of release/2.x @ " in ws.engine.map("")
    status = ws.status()
    assert f"from {url} project 7" in status and "intelligraph sync" in status

    # the pod's project moves on; one command with no arguments brings the snapshot up to date
    write_tree(shapes_repo, {"src/extra.ts": "export function addedLater() { return 1 }\n"})
    _git(shapes_repo, "add", "-A"); _git(shapes_repo, "commit", "-qm", "two")
    publish()
    assert "addedLater (" not in Workspace(editor_repo).engine.find("addedLater")
    assert cli.main(["sync", "--cwd", editor_repo]) == 0
    assert "shapes: refreshed (release/2.x @ " in capsys.readouterr().out
    assert _Pod.seen[-1][0] == "/projects/7/sync"
    assert "addedLater" in Workspace(editor_repo).engine.find("addedLater")
    assert len(json.load(open(os.path.join(editor_repo, ".intelligraph.json")))["snapshots"]) == 1


def test_init_opencode_adds_the_server_and_lean_agent_without_losing_settings(tmp_path, capsys):
    from intelligraph import cli
    repo = write_tree(tmp_path / "app", {"src/a.ts": "export function a() { return 1 }\n"})
    with open(os.path.join(repo, "opencode.json"), "w") as f:
        json.dump({"model": "local/qwen", "mcp": {"other": {"type": "local", "command": ["x"]}},
                   "agent": {"review": {"prompt": "review"}}}, f)
    assert cli.main(["init", "--opencode", "--cwd", repo]) == 0
    cfg = json.load(open(os.path.join(repo, "opencode.json")))
    assert cfg["model"] == "local/qwen" and "other" in cfg["mcp"] and "review" in cfg["agent"]
    assert cfg["mcp"]["intelligraph"]["command"][-1] == "serve"
    lean = cfg["agent"]["lean"]
    assert lean["mode"] == "primary" and lean["permission"]["task"] == "deny" and "default_agent" not in cfg
    assert est_tokens(lean["prompt"]) < 400 and "intelligraph_usages" in lean["prompt"]
    assert cli.main(["init", "--lean-default", "--cwd", repo]) == 0
    assert json.load(open(os.path.join(repo, "opencode.json")))["default_agent"] == "lean"
    # a config that does not parse is reported and left as it is
    with open(os.path.join(repo, "opencode.json"), "w") as f:
        f.write("{ not json")
    assert cli.main(["init", "--opencode", "--cwd", repo]) == 1
    assert open(os.path.join(repo, "opencode.json")).read() == "{ not json"
    assert "could not update opencode.json" in capsys.readouterr().out


def test_evidence_says_outright_when_a_name_exists_nowhere(shapes_repo):
    ws = Workspace(shapes_repo)
    ws.build()
    # an invented function: the note comes first, look-alikes are listed, and no code that could pass for it
    ev = chat.build_evidence(ws.engine, "What does the function renderQuantumShape do?")
    assert ev.text.startswith('NOT FOUND: "renderQuantumShape"') and "only similar" in ev.text
    assert not re.search(r"^\d+\| ", ev.text, re.M) and ev.confident and ev.tokens < 450
    # a technology the code never mentions
    ev = chat.build_evidence(ws.engine, "How does this project connect to PostgreSQL?")
    assert ev.text.startswith('NOT FOUND: "PostgreSQL"')
    # a real symbol plus an absent one: the note, then the real code
    ev = chat.build_evidence(ws.engine, "Does ShapeKind use Redis?")
    assert ev.text.startswith('NOT FOUND: "Redis"') and "export enum ShapeKind" in ev.text
    assert "only similar" not in ev.text
    # a word inside another word is not an occurrence; an identifier part is
    assert ws.engine.occurs("Shap") is False and ws.engine.occurs("kinds") is True
    assert ws.engine.occurs("ShapeKind") is True and ws.engine.occurs("Kafka") is False
