"""`intelligraph graphs`: build the optional graphs with whatever this machine has.

The real tools are not needed here: small stand-in programs play their part, so
every outcome (built, missing, crashing, hanging, writing nothing) is exercised.
"""
import os
import stat
import subprocess
import sys

import pytest

from intelligraph import graphs
from intelligraph.cli import main

FAKE_CRG = r'''
import os, sqlite3, sys
assert sys.argv[1:] == ["build"], sys.argv
os.makedirs(".code-review-graph", exist_ok=True)
p = os.path.join(".code-review-graph", "graph.db")
if os.path.exists(p):
    os.remove(p)
c = sqlite3.connect(p)
c.executescript("""
CREATE TABLE metadata(key TEXT, value TEXT);
CREATE TABLE nodes(id INTEGER PRIMARY KEY, kind TEXT, name TEXT, qualified_name TEXT, file_path TEXT,
                   line_start INT, line_end INT, parent_name TEXT, signature TEXT, docstring TEXT,
                   params TEXT, return_type TEXT, is_test INT);
CREATE TABLE edges(kind TEXT, source_qualified TEXT, target_qualified TEXT, file_path TEXT, line INT, extra TEXT);
""")
root = os.getcwd()
f = os.path.join(root, "svc", "Billing.java")
c.execute("INSERT INTO metadata VALUES('repo_root', ?)", (root,))
c.execute("INSERT INTO nodes VALUES(1,'Class','Billing',?,?,1,6,NULL,NULL,NULL,NULL,NULL,0)", (f + "::Billing", f))
c.execute("INSERT INTO nodes VALUES(2,'Function','charge',?,?,2,3,'Billing',NULL,NULL,'(int cents)','void',0)",
          (f + "::Billing.charge", f))
c.execute("INSERT INTO nodes VALUES(3,'Function','refund',?,?,4,5,'Billing',NULL,NULL,'(int cents)','void',0)",
          (f + "::Billing.refund", f))
c.execute("INSERT INTO edges VALUES('CALLS',?,?,?,4,'{}')", (f + "::Billing.refund", f + "::Billing.charge", f))
c.commit()
'''
FAKE_GRAPHIFY = r'''
import json, os, sys
assert sys.argv[1:] == ["update", "."], sys.argv
os.makedirs("graphify-out", exist_ok=True)
nodes = [{"label": n, "community": 0, "file_type": "code", "source_file": "web/cart.ts"} for n in ("a", "b", "c")]
json.dump({"nodes": nodes, "links": []}, open("graphify-out/graph.json", "w"))
json.dump({"0": "Shopping cart"}, open("graphify-out/.graphify_labels.json", "w"))
'''


def tool(bindir, name, body):
    """A stand-in program called `name` that runs the Python source `body`."""
    os.makedirs(bindir, exist_ok=True)
    src = os.path.join(bindir, name + "_impl.py")
    with open(src, "w", encoding="utf-8") as f:
        f.write(body)
    if os.name == "nt":
        with open(os.path.join(bindir, name + ".bat"), "w") as f:
            f.write(f'@"{sys.executable}" "{src}" %*\n')
    else:
        p = os.path.join(bindir, name)
        with open(p, "w") as f:
            f.write(f'#!/bin/sh\nexec "{sys.executable}" "{src}" "$@"\n')
        os.chmod(p, os.stat(p).st_mode | stat.S_IXUSR)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    root = tmp_path / "shop"
    (root / "web").mkdir(parents=True)
    (root / "svc").mkdir()
    (root / "web" / "cart.ts").write_text("export function cartTotal(n: number) { return n * 2 }\n")
    (root / "svc" / "Billing.java").write_text(
        "class Billing {\n  void charge(int cents) {\n  }\n  void refund(int cents) { charge(-cents); }\n  }\n}\n")
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    monkeypatch.setenv("INTELLIGRAPH_HOME", str(tmp_path / "home"))
    # nothing installed unless a test puts it on PATH: hide the real tools and the importable modules
    monkeypatch.setenv("PATH", str(tmp_path / "bin") + os.pathsep + os.path.dirname(os.path.realpath("/bin/sh")))
    monkeypatch.setattr(graphs, "_python", lambda: str(tmp_path / "nowhere" / "python"))
    monkeypatch.setattr(graphs, "_has_module", lambda name: False)
    return root


def run(repo, *args):
    return main(["graphs", "--cwd", str(repo), *args])


def by_key(results):
    return {r["key"]: r for r in results}


def test_nothing_installed_is_not_an_error(repo, capsys):
    assert run(repo) == 0
    out = capsys.readouterr().out
    assert "not installed" in out and "index: layers scan" in out
    assert "That is fine" in out
    assert not (repo / ".code-review-graph").exists() and not (repo / ".code-review-graphignore").exists()
    # and the index works without them
    assert main(["find", "--cwd", str(repo), "cartTotal"]) == 0
    assert "web/cart.ts" in capsys.readouterr().out


def test_both_tools_build_and_reach_the_index(repo, tmp_path, capsys):
    tool(tmp_path / "bin", "code-review-graph", FAKE_CRG)
    tool(tmp_path / "bin", "graphify", FAKE_GRAPHIFY)
    assert run(repo) == 0
    out = capsys.readouterr().out
    assert "code-review-graph  built" in out and "graphify           built" in out
    assert "layers scan+crg+graphify" in out
    assert "code-review-graph: 1 file in other languages (3 symbols" in out and "graphify: 1 named area" in out
    # a Java method the scanners cannot read is now found, with its caller
    assert main(["usages", "--cwd", str(repo), "charge"]) == 0
    assert "Billing.refund" in capsys.readouterr().out


def test_one_tool_missing_does_not_stop_the_other(repo, tmp_path):
    tool(tmp_path / "bin", "graphify", FAKE_GRAPHIFY)
    r = by_key(graphs.build(str(repo)))
    assert r["crg"]["status"] == "not installed" and r["graphify"]["status"] == "built"


def test_a_crashing_tool_is_reported_and_the_rest_goes_on(repo, tmp_path, capsys):
    tool(tmp_path / "bin", "code-review-graph", "import sys\nprint('tree-sitter grammar missing')\nsys.exit(3)\n")
    tool(tmp_path / "bin", "graphify", FAKE_GRAPHIFY)
    assert run(repo) == 0                      # by default a graph that cannot be built is not a failure
    out = capsys.readouterr().out
    assert "failed - exit code 3: tree-sitter grammar missing" in out
    assert "graphify           built" in out and "layers scan+graphify" in out
    assert run(repo, "--strict") == 1          # for a pipeline that wants to know


def test_a_hanging_tool_is_stopped(repo, tmp_path):
    tool(tmp_path / "bin", "code-review-graph", "import time\ntime.sleep(60)\n")
    r = by_key(graphs.build(str(repo), only=("crg",), timeout=1))
    assert r["crg"]["status"] == "timed out" and r["crg"]["seconds"] < 20


def test_a_tool_that_writes_nothing_is_reported(repo, tmp_path):
    tool(tmp_path / "bin", "graphify", "print('0 files changed')\n")
    r = by_key(graphs.build(str(repo), only=("graphify",)))
    assert r["graphify"]["status"] == "no output" and "0 files changed" in r["graphify"]["detail"]


def test_an_older_graph_is_kept_when_the_build_fails(repo, tmp_path):
    tool(tmp_path / "bin", "code-review-graph", FAKE_CRG)
    assert by_key(graphs.build(str(repo), only=("crg",)))["crg"]["status"] == "built"
    tool(tmp_path / "bin", "code-review-graph", "import sys\nsys.exit(1)\n")
    r = by_key(graphs.build(str(repo), only=("crg",)))["crg"]
    assert r["status"] == "failed" and r["graph"].endswith("graph.db") and "using the graph that is there" in r["detail"]


def test_if_missing_leaves_an_existing_graph_alone(repo, tmp_path):
    tool(tmp_path / "bin", "code-review-graph", FAKE_CRG)
    graphs.build(str(repo), only=("crg",))
    db = repo / ".code-review-graph" / "graph.db"
    before = db.stat().st_mtime_ns
    tool(tmp_path / "bin", "code-review-graph", "raise SystemExit('must not run')\n")
    r = by_key(graphs.build(str(repo), only=("crg",), if_missing=True))["crg"]
    assert r["status"] == "kept" and db.stat().st_mtime_ns == before


def test_the_tool_is_found_next_to_python_when_not_on_path(repo, tmp_path, monkeypatch):
    venv_bin = tmp_path / "venv" / ("Scripts" if os.name == "nt" else "bin")
    tool(venv_bin, "code-review-graph", FAKE_CRG)
    monkeypatch.setattr(graphs, "_python", lambda: str(venv_bin / "python"))
    assert graphs.locate("crg")["cmd"] and not graphs.locate("graphify")["cmd"]


def test_the_checkout_stays_clean_and_the_ignore_file_is_not_overwritten(repo, tmp_path):
    tool(tmp_path / "bin", "code-review-graph", FAKE_CRG)
    (repo / ".code-review-graphignore").write_text("mine/**\n")
    graphs.build(str(repo), only=("crg",))
    assert (repo / ".code-review-graphignore").read_text() == "mine/**\n"
    graphs.build(str(repo), only=("crg",))                      # twice: the exclude lines are added once
    exclude = (repo / ".git" / "info" / "exclude").read_text()
    assert exclude.count(".code-review-graph/") == 1 and "graphify-out/" in exclude
    status = subprocess.run(["git", "status", "--short"], cwd=repo, capture_output=True, text=True).stdout
    assert ".code-review-graph/" not in status and "graphify-out" not in status


def test_check_runs_nothing(repo, tmp_path, capsys):
    tool(tmp_path / "bin", "code-review-graph", "raise SystemExit('must not run')\n")
    assert run(repo, "--check") == 0
    out = capsys.readouterr().out
    assert "code-review-graph  installed" in out and "no graph yet" in out
    assert "graphify           not installed" in out
    assert not (repo / ".code-review-graph").exists()


def test_an_unknown_graph_name_is_refused(repo, capsys):
    assert run(repo, "--only", "neo4j") == 2
    assert "unknown graph" in capsys.readouterr().out


def test_a_module_run_with_python_m_counts_as_installed(repo, monkeypatch):
    monkeypatch.setattr(graphs, "_has_module", lambda name: name == "graphify")
    found = graphs.locate("graphify")
    assert found["cmd"][1:] == ["-m", "graphify"] and not graphs.locate("crg")["cmd"]


PACKAGE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "intelligraph")


@pytest.mark.skipif(not hasattr(sys, "stdlib_module_names"), reason="the list of standard modules is new in 3.10")
def test_no_file_of_the_package_imports_anything_outside_the_standard_library():
    """The closed-network promise, read from the source: every import, also one inside a function."""
    import ast
    outside = {}
    for name in sorted(os.listdir(PACKAGE)):
        if not name.endswith(".py"):
            continue
        with open(os.path.join(PACKAGE, name), encoding="utf-8") as f:
            tree = ast.parse(f.read())
        for node in ast.walk(tree):
            mods = []
            if isinstance(node, ast.Import):
                mods = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                mods = [node.module or ""]
            for m in mods:
                top = m.split(".")[0]
                if top not in sys.stdlib_module_names and top != "intelligraph":
                    outside.setdefault(name, set()).add(top)
    assert outside == {}


def test_every_module_loads_on_a_python_with_nothing_installed():
    code = ("import pkgutil, importlib, intelligraph\n"
            "for m in pkgutil.iter_modules(intelligraph.__path__):\n"
            "    importlib.import_module('intelligraph.' + m.name)\n"
            "print('ok')\n")
    # -S: no site-packages at all
    r = subprocess.run([sys.executable, "-S", "-c", code], capture_output=True, text=True,
                       env={**os.environ, "PYTHONPATH": os.path.dirname(PACKAGE)})
    assert r.returncode == 0 and r.stdout.strip() == "ok", r.stderr
