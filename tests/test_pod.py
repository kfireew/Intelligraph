"""The pod (backend/app.py): index at build time, chat and docs from the index,
snapshot download. Skipped when Flask is not installed."""
import io
import json
import os
import sys
import zipfile

import pytest

pytest.importorskip("flask")
pytest.importorskip("requests")

from conftest import SHAPES_LIB, write_tree      # noqa: E402

BACKEND = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "backend")


@pytest.fixture(scope="module")
def pod(tmp_path_factory):
    base = tmp_path_factory.mktemp("pod")
    os.environ.update({
        "INTELLIGRAPH_ARTIFACTS_DIR": str(base / "artifacts"),
        "INTELLIGRAPH_DB": str(base / "pod.db"),
        "INTELLIGRAPH_REQUIRE_SSO": "false",
        "LLM_ALLOWED_HOSTS": "llm.test",
    })
    sys.path.insert(0, BACKEND)
    import app as app_module
    app_module.app.config["TESTING"] = True
    app_module.ARTIFACTS_DIR = str(base / "artifacts")
    app_module.ALLOWED_LLM_HOSTS = {"llm.test"}
    return app_module


@pytest.fixture
def project(pod, tmp_path):
    """A project as it is after a clone+build: indexed, checkout deleted."""
    repo = write_tree(tmp_path / "checkout", SHAPES_LIB)
    proj = {"name": "shapes", "status": "building", "repo_dir": repo}
    pod._PROJECTS.setdefault("local", {})[41] = proj
    pod.KEEP_REPO_AFTER_BUILD = False
    pod._relocate_artifacts(41, proj, repo)
    assert not os.path.exists(repo), "the pod removes the checkout after building"
    proj["status"] = "ready"
    yield proj
    pod._PROJECTS["local"].pop(41, None)


class FakeResponse:
    status_code = 200
    text = "ok"
    encoding = "utf-8"

    def __init__(self, content):
        self._content = content

    def json(self):
        return {"choices": [{"message": {"content": self._content}}], "usage": {"total_tokens": 7}}


def _events(resp):
    return [json.loads(l) for l in resp.data.decode().splitlines() if l.strip()]


def test_chat_answers_from_a_small_evidence_pack(pod, project, monkeypatch):
    sent = []

    def fake_post(url, json=None, **kw):
        sent.append(json)
        return FakeResponse("<think>...</think>It is an enum in `src/kinds.ts:2`; also see src/invented.ts.")

    monkeypatch.setattr(pod.requests, "post", fake_post)
    with pod.app.test_client() as c:
        r = c.post("/api/v1/projects/41/completions", json={
            "prompt": "what would break if I add a value to ShapeKind?",
            "llm_url": "https://llm.test/v1/chat/completions", "model": "qwen-test"})
    ev = _events(r)
    assert [e["type"] for e in ev] == ["progress", "progress", "answer"]
    a = ev[-1]
    assert a["answer"].startswith("It is an enum")
    assert a["context_used"] and a["intent"] == "usages"
    assert "src/kinds.ts" in a["sources"]["files"]
    assert a["path_warnings"] == ["src/invented.ts"]
    assert a["context_stats"]["tokens"] <= 2200
    assert len(sent) == 1, "one model call for a clear question"
    user_msg = sent[0]["messages"][-1]["content"]
    assert "Record<ShapeKind" in user_msg
    total = sum(len(m["content"]) for m in sent[0]["messages"]) / 3.3
    assert total < 2800, "prompt + evidence stay well under 3k tokens"


def test_chat_refuses_hosts_that_are_not_allowed(pod, project):
    with pod.app.test_client() as c:
        r = c.post("/api/v1/projects/41/completions", json={
            "prompt": "hi", "llm_url": "https://evil.example/v1/chat/completions", "model": "m"})
    assert _events(r)[-1] == {"type": "error", "step": "init", "error": "LLM provider not allowed"}


def test_chat_reports_model_errors_without_crashing(pod, project, monkeypatch):
    class Boom(FakeResponse):
        status_code = 503
        text = "overloaded"
    monkeypatch.setattr(pod.requests, "post", lambda *a, **k: Boom(""))
    with pod.app.test_client() as c:
        r = c.post("/api/v1/projects/41/completions", json={
            "prompt": "where is ShapeKind defined?", "llm_url": "https://llm.test/v1", "model": "m"})
    last = _events(r)[-1]
    assert last["type"] == "error" and "503" in last["error"]


def test_evidence_endpoint_needs_no_model(pod, project):
    with pod.app.test_client() as c:
        r = c.post("/api/v1/projects/41/evidence", json={"prompt": "where is area defined?"})
        assert r.status_code == 200
        d = r.get_json()
        assert "geometry.ts" in d["evidence"] and d["tokens"] < 1500
        assert c.post("/api/v1/projects/41/evidence", json={}).status_code == 400
        assert c.post("/api/v1/projects/999/evidence", json={"prompt": "x"}).status_code == 404


def test_docs_endpoint_returns_markdown(pod, project):
    with pod.app.test_client() as c:
        d = c.get("/api/v1/projects/41/docs").get_json()
    assert "README.md" in d["files"] and d["count"] >= 2
    assert "ShapeKind" in "".join(d["files"].values())


def test_sync_serves_the_snapshot_index(pod, project, tmp_path):
    with pod.app.test_client() as c:
        r = c.get("/projects/41/sync")
    assert r.status_code == 200
    zf = zipfile.ZipFile(io.BytesIO(r.data))
    assert "intelligraph.db" in zf.namelist()
    dest = tmp_path / "shapes.db"
    dest.write_bytes(zf.read("intelligraph.db"))
    from intelligraph.index import Index
    from intelligraph.query import Engine
    eng = Engine([Index("snapshot://shapes", str(dest), "shapes")])
    assert "export enum ShapeKind" in eng.show("ShapeKind")


def test_project_without_an_index_gets_a_clear_message(pod, monkeypatch):
    pod._PROJECTS.setdefault("local", {})[42] = {"name": "old", "status": "ready"}
    monkeypatch.setattr(pod.requests, "post", lambda *a, **k: FakeResponse("I have no code to look at."))
    try:
        with pod.app.test_client() as c:
            assert c.get("/api/v1/projects/42/docs").status_code == 409
            r = c.post("/api/v1/projects/42/completions", json={
                "prompt": "hello", "llm_url": "https://llm.test/v1", "model": "m"})
        a = _events(r)[-1]
        assert a["type"] == "answer" and a["context_used"] is False
        assert "no index" in a["context_stats"]["reason"]
    finally:
        pod._PROJECTS["local"].pop(42, None)


def test_index_is_found_after_the_data_volume_moves(pod, project, tmp_path):
    """The path stored with a project is absolute; a remounted volume must not orphan the index."""
    import shutil
    old_dir = pod.ARTIFACTS_DIR
    new_dir = str(tmp_path / "moved")
    shutil.move(old_dir, new_dir)
    pod.ARTIFACTS_DIR = new_dir
    try:
        assert not os.path.exists(project["ig_index_path"])
        with pod.app.test_client() as c:
            r = c.post("/api/v1/projects/41/evidence", json={"prompt": "what uses ShapeKind?"})
            assert r.status_code == 200 and "ShapeKind" in r.get_json()["evidence"]
            assert c.get("/projects/41/sync").status_code == 200
    finally:
        shutil.move(new_dir, old_dir)
        pod.ARTIFACTS_DIR = old_dir


def test_stored_snapshot_survives_a_schema_change(tmp_path, monkeypatch):
    """The pod deletes the checkout, so the snapshot is the only copy of the source. A new
    version of the scanners must convert it, not empty it."""
    import shutil
    import sqlite3
    from intelligraph import index as index_mod
    from intelligraph.index import Index, LAYER_FILE_MTIME
    from intelligraph.query import Engine

    repo = write_tree(tmp_path / "shop", {
        "tsconfig.json": '{"compilerOptions": {"paths": {"@/*": ["./src/*"]}}}',
        "src/money.ts": "/** Formats cents. */\nexport function fmt(n: number) { return (n / 100).toFixed(2) }\n",
        "src/cart.ts": "import { fmt } from '@/money'\nexport const total = (n: number) => fmt(n)\n",
    })
    db = str(tmp_path / "snap.db")
    idx = Index(repo, db, name="shop", snapshot=True)
    idx.build()
    c = idx.conn()
    # what a graph layer and the summary harvest add on top of the scan
    c.execute("INSERT INTO files(path, lang, mtime, size, nlines, role) VALUES('svc/Pay.java','java',?,10,3,0)",
              (LAYER_FILE_MTIME,))
    jid = c.execute("SELECT id FROM files WHERE path='svc/Pay.java'").fetchone()[0]
    c.execute("INSERT INTO symbols(file_id, name, lname, qname, kind, line, end, parent, sig, doc, exported, layer)"
              " VALUES(?, 'Pay', 'pay', 'Pay', 'class', 1, 3, '', 'class Pay', '', 1, 'crg')", (jid,))
    c.execute("INSERT INTO notes VALUES('src', 'area', 'Checkout maths', 'graphify')")
    c.execute("UPDATE meta SET value='3' WHERE key='schema'")       # written by an older version
    c.commit()
    idx.close()
    shutil.rmtree(repo)

    again = Index(repo, db, name="shop")
    assert again.snapshot and again.meta("schema") == index_mod.SCHEMA_VERSION
    eng = Engine([again])
    assert "toFixed(2)" in eng.show("fmt")                           # source text kept
    assert "src/cart.ts:2" in eng.usages("fmt")                      # alias still resolves
    assert "svc/Pay.java" in eng.find("Pay")                         # layer symbol carried over
    raw = sqlite3.connect(db)
    assert raw.execute("SELECT text FROM notes WHERE layer='graphify'").fetchone()[0] == "Checkout maths"
    assert not [r for r in raw.execute("SELECT name FROM sqlite_master WHERE name LIKE 'old_%'")]
