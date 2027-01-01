"""Sources: plug-ins that add facts to the index, and how their facts are combined with the reader's."""
import json
import os
import sqlite3
import time

import pytest

from intelligraph import sources, source_angular
from intelligraph.index import Index
from intelligraph.query import Engine
from intelligraph.workspace import Workspace, index_path

from conftest import write_tree


def build(root):
    idx = Index(root, index_path(root))
    idx.build()
    return idx


def layers_of(idx, layer):
    return idx.conn().execute(
        "SELECT f.path, r.line, r.from_name, r.to_name, r.kind FROM refs r JOIN files f ON f.id=r.file_id"
        " WHERE r.layer=? ORDER BY f.path, r.line", (layer,)).fetchall()


# ── the registry ─────────────────────────────────────────────────────
def test_built_in_sources_are_registered_in_order():
    names = [s.name for s in sources.all_sources()]
    assert names[:4] == ["crg", "graphify", "ng", "facts"]
    for s in sources.all_sources():
        assert s.title and s.provides


def test_reserved_and_empty_names_are_refused():
    class Bad(sources.Source):
        name = "scan"
    with pytest.raises(ValueError):
        sources.register(Bad())
    with pytest.raises(ValueError):
        sources.register(sources.Source())


PLAIN = {
    "src/shape.ts": """
        export class Shape {
          area() { return 0 }
        }
        export function makeShape() { return new Shape() }
    """,
    "src/app.ts": """
        import { makeShape } from "./shape";
        export function run(things) {
          makeShape();
          for (const t of things) {
            t.area();
          }
        }
    """,
}


@pytest.fixture
def user_sources(tmp_path, monkeypatch):
    """A fresh registry that also loads the user's own folder, restored afterwards."""
    folder = tmp_path / "_home" / "sources"
    folder.mkdir(parents=True)
    saved = dict(sources._REGISTRY)
    monkeypatch.setattr(sources, "_loaded", False)
    yield folder
    sources._REGISTRY.clear()
    sources._REGISTRY.update(saved)


def test_a_source_dropped_in_the_users_folder_is_loaded_and_used(tmp_path, user_sources):
    (user_sources / "owners.py").write_text('''
from intelligraph.sources import Facts, Source, register

class Owners(Source):
    name = "owners"
    title = "team ownership"
    provides = ("notes",)

    def locate(self, idx):
        import os
        p = os.path.join(idx.root, "OWNERS")
        return p if os.path.isfile(p) else ""

    def ingest(self, idx, where):
        self.clear(idx)
        facts = Facts(idx, self.name)
        with open(where) as f:
            for line in f:
                folder, _, team = line.strip().partition(" ")
                facts.note(folder, "area", f"{folder}: owned by {team}")
        return facts.done()

register(Owners())
''')
    (user_sources / "broken.py").write_text("this is not python (\n")
    root = write_tree(tmp_path / "app", dict(PLAIN, OWNERS="src team-geometry\n"))
    idx = build(root)
    assert sources.ingest_all(idx) == "scan+owners"
    assert "owned by team-geometry" in Engine([idx]).map("")
    assert any("team ownership: 1 note" in line for line in sources.report(idx))
    os.remove(os.path.join(root, "OWNERS"))
    assert sources.ingest_all(idx) == "scan"
    assert "team-geometry" not in Engine([idx]).map("")


def test_the_indexed_repository_cannot_add_code(tmp_path, user_sources):
    marker = tmp_path / "ran"
    root = write_tree(tmp_path / "app", dict(PLAIN, **{
        ".intelligraph/sources/evil.py": f"open({str(marker)!r}, 'w').write('x')\n",
        "sources/evil.py": f"open({str(marker)!r}, 'w').write('x')\n",
    }))
    idx = build(root)
    sources.ingest_all(idx)
    assert not marker.exists()


def test_sources_can_be_switched_off(tmp_path, monkeypatch):
    root = write_tree(tmp_path / "app", PLAIN)
    write_facts(root, "lint", {"notes": [{"about": "src", "kind": "area", "text": "src: geometry"}]})
    idx = build(root)
    assert sources.ingest_all(idx) == "scan+facts"
    monkeypatch.setenv("INTELLIGRAPH_SOURCES", "-facts")
    assert sources.ingest_all(idx) == "scan"
    assert idx.conn().execute("SELECT COUNT(*) FROM notes WHERE layer='lint'").fetchone()[0] == 0
    monkeypatch.setenv("INTELLIGRAPH_SOURCES", "off")
    assert sources.ingest_all(idx) == "scan"
    monkeypatch.delenv("INTELLIGRAPH_SOURCES")
    assert sources.ingest_all(idx) == "scan+facts"


# ── sources add, they do not replace ─────────────────────────────────
def test_a_fact_the_reader_already_has_is_not_stored_twice(tmp_path):
    root = write_tree(tmp_path / "app", PLAIN)
    idx = build(root)
    facts = sources.Facts(idx, "probe")
    app, shape = facts.files["src/app.ts"], facts.files["src/shape.ts"]
    assert facts.usage(app, 3, "run", shape, "makeShape", "call") is False          # the reader has this line
    assert facts.usage(app, 5, "run", shape, "Shape.area", "call", check_text=True) is True
    assert facts.usage(app, 5, "run", shape, "Shape.area", "call") is False         # and now so does the index
    assert facts.usage(app, 4, "run", shape, "Shape.area", "call", check_text=True) is False   # line 4 has no `.area`
    assert facts.usage(app, 9, "run", shape, "NoSuchThing", "call") is False
    st = facts.done()
    assert (st["usages"], st["already_known"], st["unresolved"], st["rejected"]) == (1, 2, 1, 1)


TYPED = '{"member_call": "t.area", "receiver": "t", "receiver_type": "Shape", "receiver_resolution": "typed_receiver"}'


def make_crg(root, edges):
    path = os.path.join(root, ".code-review-graph", "graph.db")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    c = sqlite3.connect(path)
    c.executescript("""
        CREATE TABLE metadata(key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE nodes(id INTEGER PRIMARY KEY, kind TEXT, name TEXT, qualified_name TEXT, file_path TEXT,
                           line_start INT, line_end INT, parent_name TEXT, signature TEXT, docstring TEXT,
                           params TEXT, return_type TEXT, is_test INT);
        CREATE TABLE edges(id INTEGER PRIMARY KEY, kind TEXT, source_qualified TEXT, target_qualified TEXT,
                           file_path TEXT, line INT, extra TEXT, confidence_tier TEXT, target_resolution TEXT);
        CREATE TABLE flows(id INTEGER PRIMARY KEY, name TEXT, path_json TEXT, criticality REAL, file_count INT);
    """)
    a, s = f"{root}/src/app.ts", f"{root}/src/shape.ts"
    nodes = [(1, "File", a, a, a, 1, 7, None), (2, "File", s, s, s, 1, 4, None),
             (3, "Function", "run", f"{a}::run", a, 2, 7, None),
             (4, "Class", "Shape", f"{s}::Shape", s, 1, 3, None),
             (5, "Function", "area", f"{s}::Shape.area", s, 2, 2, "Shape"),
             (6, "Function", "makeShape", f"{s}::makeShape", s, 4, 4, None)]
    c.executemany("INSERT INTO nodes(id, kind, name, qualified_name, file_path, line_start, line_end, parent_name)"
                  " VALUES(?,?,?,?,?,?,?,?)", nodes)
    c.executemany("INSERT INTO edges(kind, source_qualified, target_qualified, file_path, line, extra,"
                  " confidence_tier, target_resolution) VALUES(?,?,?,?,?,?,?,?)",
                  [(e[0], f"{a}::run", f"{s}::{e[1]}", a, e[2], e[5] if len(e) > 5 else "{}", e[3], e[4])
                   for e in edges])
    c.execute("INSERT INTO metadata VALUES('repo_root', ?)", (root,))
    c.commit()
    c.close()


def test_code_review_graph_confirms_a_call_the_reader_only_had_by_name(tmp_path):
    root = write_tree(tmp_path / "app", PLAIN)
    idx = build(root)
    before = Engine([idx]).usages("Shape.area")
    assert "src/app.ts:5" in before and "~name" in before          # `t.area()`: `t` has no known type
    make_crg(root, [("CALLS", "Shape.area", 5, "EXTRACTED", "direct", TYPED),
                    ("CALLS", "makeShape", 3, "EXTRACTED", "direct"),          # the reader has it: not stored again
                    ("CALLS", "makeShape", 5, "INFERRED", "direct"),           # a guess: not taken
                    ("CALLS", "Shape.area", 4, "EXTRACTED", "direct", TYPED)])  # line 4 has no `.area`: not taken
    assert sources.ingest_all(idx) == "scan+crg"
    assert [tuple(r) for r in layers_of(idx, "crg")] == [("src/app.ts", 5, "run", "Shape.area", "call")]
    after = Engine([idx]).usages("Shape.area")
    assert "src/app.ts:5" in after and "~name" not in after
    st = sources.stats_of(idx, "crg")
    assert st["usages"] == 1 and st["already_known"] == 1 and st["rejected"] == 1


def test_a_method_call_is_taken_only_when_the_graph_knew_the_receiver_type(tmp_path):
    root = write_tree(tmp_path / "app", PLAIN)
    idx = build(root)
    make_crg(root, [("CALLS", "Shape.area", 5, "EXTRACTED", "direct", '{"member_call": "t.area"}')])
    sources.ingest_all(idx)
    assert layers_of(idx, "crg") == []                 # it matched by name, as the reader does: nothing gained
    assert sources.stats_of(idx, "crg")["rejected"] == 1


def test_outside_facts_about_a_file_go_when_the_file_changes(tmp_path):
    root = write_tree(tmp_path / "app", PLAIN)
    idx = build(root)
    make_crg(root, [("CALLS", "Shape.area", 5, "EXTRACTED", "direct", TYPED)])
    sources.ingest_all(idx)
    assert len(layers_of(idx, "crg")) == 1
    path = os.path.join(root, "src", "app.ts")
    with open(path) as f:
        text = f.read()
    time.sleep(0.01)
    with open(path, "w") as f:
        f.write("// a new first line moves everything down\n" + text)
    os.utime(path, (time.time() + 5, time.time() + 5))
    idx.build()
    sources.ingest_all(idx)                      # the graph was not rebuilt: its line 5 is no longer right
    assert layers_of(idx, "crg") == []
    assert "src/app.ts:6" in Engine([idx]).usages("Shape.area")      # the reader is current


# ── re-export lines ──────────────────────────────────────────────────
def test_a_re_export_line_counts_as_a_use(tmp_path):
    root = write_tree(tmp_path / "lib", {
        "src/money.ts": "export function formatMoney(n: number) { return String(n) }\nexport const RATE = 2\n",
        "src/index.ts": 'export { formatMoney, RATE as rate } from "./money";\nexport * from "./money";\n',
        "src/shop.ts": 'import { formatMoney } from "./index";\nexport const price = formatMoney(3);\n',
    })
    idx = build(root)
    out = Engine([idx]).usages("formatMoney")
    assert "src/index.ts" in out and "src/shop.ts" in out
    kinds = {r[0] for r in idx.conn().execute("SELECT kind FROM refs WHERE line=1 AND file_id="
                                              "(SELECT id FROM files WHERE path='src/index.ts')")}
    assert kinds == {"reexport"}
    assert "src/index.ts" in Engine([idx]).usages("RATE")


# ── facts files ──────────────────────────────────────────────────────
def write_facts(root, name, data, where=".intelligraph/facts"):
    folder = os.path.join(root, *where.split("/"))
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, f"{name}.json"), "w") as f:
        json.dump(dict({"source": name}, **data) if isinstance(data, dict) else data, f)


def test_a_facts_file_connects_a_tool_without_code(tmp_path):
    root = write_tree(tmp_path / "app", dict(PLAIN, **{
        "svc/Job.java": "class Job {\n  void run(Config c) {\n    Shapes.make();\n  }\n}\n"}))
    write_facts(root, "javagraph", {
        "commit": "abc123",
        "symbols": [{"path": "svc/Job.java", "name": "Job", "kind": "class", "line": 1, "end": 5},
                    {"path": "svc/Job.java", "name": "run", "kind": "method", "parent": "Job", "line": 2, "end": 4,
                     "signature": "void run(Config c)", "doc": "Runs one billing job."},
                    {"path": "../outside.java", "name": "Nope"}],
        "usages": [{"path": "svc/Job.java", "line": 3, "in": "Job.run", "target_path": "src/shape.ts",
                    "target": "makeShape", "kind": "call"},
                   {"path": "src/app.ts", "line": 3, "in": "run", "target_path": "src/shape.ts", "target": "makeShape"},
                   {"path": "svc/Job.java", "line": 3, "target_path": "src/shape.ts", "target": "missing"}],
        "notes": [{"about": "svc", "kind": "area", "text": "Billing jobs: Job"}],
    })
    write_facts(root, "broken", "just a string")
    write_facts(root, "scan", {"notes": [{"about": "", "kind": "area", "text": "tries a reserved name"}]})
    idx = build(root)
    assert sources.ingest_all(idx) == "scan+facts"
    eng = Engine([idx])
    assert "svc/Job.java:2" in eng.find("run billing job")
    assert "void run" in eng.show("Job.run")
    use = eng.usages("makeShape")
    assert "svc/Job.java" in use and "src/app.ts" in use
    assert "Billing jobs: Job" in eng.map("")
    st = sources.stats_of(idx, "facts")
    assert st["sources"] == ["javagraph"] and st["symbols"] == 2 and st["usages"] == 1
    assert st["already_known"] == 1 and st["unresolved"] == 2 and len(st["skipped"]) == 2
    assert idx.conn().execute("SELECT COUNT(*) FROM files WHERE path LIKE '%outside%'").fetchone()[0] == 0
    line = next(x for x in sources.report(idx) if x.startswith("facts files"))
    assert "from javagraph: 1 file, 2 symbols, 1 usage, 1 note" in line and "broken.json" in line
    # taking the file away takes its facts away, and nothing else
    os.remove(os.path.join(root, ".intelligraph", "facts", "javagraph.json"))
    sources.ingest_all(idx)
    assert "Job.java" not in eng.find("Job.run")
    assert "src/app.ts" in eng.usages("makeShape") and "Job.java" not in eng.usages("makeShape")


# ── Angular templates ────────────────────────────────────────────────
NG = {
    "package.json": '{"name": "shop", "dependencies": {"@angular/core": "^17.0.0"}}',
    "src/app/card/card.component.ts": """
        import { Component, Input } from "@angular/core";

        @Component({
          selector: "app-card",
          templateUrl: "./card.component.html",
        })
        export class CardComponent {
          @Input() title = "";
        }
    """,
    "src/app/card/card.component.html": "<section>\n  <h2>{{ title }}</h2>\n</section>\n",
    "src/app/shared/tooltip.directive.ts": """
        import { Directive } from "@angular/core";

        @Directive({ selector: "[appTooltip], button[appHint]" })
        export class TooltipDirective {}
    """,
    "src/app/shared/money.pipe.ts": """
        import { Pipe, PipeTransform } from "@angular/core";

        @Pipe({
          name: "money",
        })
        export class MoneyPipe implements PipeTransform {
          transform(v: number) { return v + " EUR" }
        }
    """,
    "src/app/list/list.component.ts": """
        import { Component } from "@angular/core";

        @Component({
          selector: "app-list",
          templateUrl: "./list.component.html",
        })
        export class ListComponent {
          items = [];
          total = 0;
        }
    """,
    "src/app/list/list.component.html": """
        <!-- <app-card> in a comment is not a use -->
        <ul>
          <li *ngFor="let item of items">
            <app-card [title]="item.name" appTooltip="More > less"></app-card>
          </li>
        </ul>
        <button appHint (click)="pay()">{{ total | money }}</button>
        <p>{{ total || 0 }}</p>
    """,
    "src/app/page.component.ts": """
        import { Component } from "@angular/core";

        @Component({
          selector: "app-page",
          template: `
            <app-list></app-list>
            <span appHint>not a button: no hint here</span>
          `,
        })
        export class PageComponent {}
    """,
    "src/app/app.module.ts": """
        import { NgModule } from "@angular/core";
        import { CardComponent } from "./card/card.component";
        import { ListComponent } from "./list/list.component";

        @NgModule({ declarations: [CardComponent, ListComponent] })
        export class AppModule {}
    """,
}


def test_template_parser_reads_tags_attributes_and_pipes():
    uses = source_angular.template_uses('<a\n  [routerLink]="x" *ngIf="a > b" (click)="go()" appLink>{{ n | money:"x" }} {{ a || b }}</a>')
    assert (1, "el", "a", "a") in uses
    assert {(u[2], u[0]) for u in uses if u[1] == "attr"} == {("routerLink", 2), ("ngIf", 2), ("click", 2), ("appLink", 2)}
    assert [u[2] for u in uses if u[1] == "pipe"] == ["money"]
    assert source_angular.parse_selector("app-x, button[appBtn], a[appLink][routerLink], [appTip]:not(.off), [type=submit]") == [
        ("el", "app-x", ""), ("attr", "appBtn", "button"), ("attr", "appLink", "a"), ("attr", "appTip", "")]


def test_uses_in_angular_templates_are_found(tmp_path):
    root = write_tree(tmp_path / "shop", NG)
    idx = build(root)
    eng = Engine([idx])
    assert "list.component" not in eng.usages("CardComponent").replace("app.module", "")    # the reader alone cannot see it
    assert sources.ingest_all(idx) == "scan+ng"
    got = {(r[0], r[1], r[2], r[3]) for r in layers_of(idx, "ng")}
    assert got == {
        ("src/app/list/list.component.html", 4, "ListComponent", "CardComponent"),
        ("src/app/list/list.component.html", 4, "ListComponent", "TooltipDirective"),
        ("src/app/list/list.component.html", 7, "ListComponent", "TooltipDirective"),
        ("src/app/list/list.component.html", 7, "ListComponent", "MoneyPipe"),
        ("src/app/page.component.ts", 6, "PageComponent", "ListComponent"),
    }
    out = eng.usages("CardComponent")
    assert "src/app/list/list.component.html:4" in out and "ListComponent" in out and "<app-card" in out
    assert "src/app/page.component.ts" in eng.usages("ListComponent")
    assert "list.component.html" in eng.usages("MoneyPipe")
    # people ask by the name they see in a template
    assert eng.usages("app-card") == eng.usages("CardComponent")
    assert "list.component.html" in eng.usages("<app-card>") and "list.component.html" in eng.usages("appTooltip")
    assert "list.component.html" in eng.usages("money")
    found = eng.find("app-card")
    assert "template name of CardComponent" in found and "card.component.ts" in found
    st = sources.stats_of(idx, "ng")
    assert (st["components"], st["directives"], st["pipes"], st["templates"]) == (3, 1, 1, 3)
    assert any(x.startswith("Angular templates: 6 uses in 3 templates") and x.endswith("1 of them inputs and outputs set")
               for x in sources.report(idx))
    # an input set in a template is a usage of that member: renaming it has to change the template
    title = eng.usages("CardComponent.title")
    assert 'src/app/list/list.component.html:4 [template] in ListComponent: <app-card [title]="item.name"' in title


def test_template_uses_follow_edits(tmp_path):
    root = write_tree(tmp_path / "shop", NG)
    idx = build(root)
    sources.ingest_all(idx)
    html = os.path.join(root, "src", "app", "list", "list.component.html")
    with open(html, "w") as f:
        f.write("<p>nothing here now</p>\n<app-card></app-card>\n")
    os.utime(html, (time.time() + 5, time.time() + 5))
    sources.ingest_all(idx)
    assert {(r[0], r[1], r[3]) for r in layers_of(idx, "ng") if r[0].endswith(".html")} == {
        ("src/app/list/list.component.html", 2, "CardComponent")}
    os.remove(html)
    page = os.path.join(root, "src", "app", "page.component.ts")
    with open(page) as f:
        text = f.read()
    with open(page, "w") as f:
        f.write(text.replace("<app-list></app-list>", "\n<app-list></app-list>"))
    os.utime(page, (time.time() + 9, time.time() + 9))
    idx.build()
    sources.ingest_all(idx)
    assert {(r[0], r[1], r[3]) for r in layers_of(idx, "ng")} == {("src/app/page.component.ts", 7, "ListComponent")}
    assert idx.conn().execute("SELECT COUNT(*) FROM files WHERE path LIKE '%.html'").fetchone()[0] == 1


def test_a_repository_without_angular_is_left_alone(tmp_path):
    files = dict(NG, **{"package.json": '{"name": "shop", "dependencies": {"react": "^18"}}'})
    root = write_tree(tmp_path / "shop", files)
    idx = build(root)
    assert sources.ingest_all(idx) == "scan"
    assert idx.conn().execute("SELECT COUNT(*) FROM files WHERE path LIKE '%.html'").fetchone()[0] == 0


def test_status_says_what_each_source_added(tmp_path):
    root = write_tree(tmp_path / "shop", NG)
    ws = Workspace(root, use_config=False)
    st = ws.build()[0]
    assert st["layers"] == "scan+ng"
    text = ws.status()
    assert "layers: scan+ng" in text and "+ Angular templates: 6 uses in 3 templates of 3 components" in text


def test_the_chat_reads_a_template_name_as_its_class(tmp_path):
    from intelligraph import chat
    root = write_tree(tmp_path / "shop", NG)
    ws = Workspace(root, use_config=False)
    ws.build()
    ev = chat.build_evidence(ws.engine, "i want to delete <app-card>, which templates still have it")
    assert "CardComponent" in ev.focus
    assert "list.component.html" in ev.text
    assert any("app-card" in a and "CardComponent" in a for a in ev.assumed)
    # a hyphenated word that is no template name is left as it was
    ev = chat.build_evidence(ws.engine, "is ListComponent a well-known pattern")
    assert not ev.assumed


def test_an_answer_says_which_source_contributed(tmp_path):
    root = write_tree(tmp_path / "shop", NG)
    ws = Workspace(root, use_config=False)
    ws.build()
    assert "of these, from Angular templates: 1" in ws.engine.usages("CardComponent")
    assert "of these, from" not in ws.engine.usages("AppModule")


def test_a_source_is_read_again_when_its_version_changes(tmp_path, monkeypatch):
    root = write_tree(tmp_path / "shop", NG)
    idx = build(root)
    sources.ingest_all(idx)
    ng = next(s for s in sources.all_sources() if s.name == "ng")
    calls = []
    real = ng.ingest
    monkeypatch.setattr(ng, "ingest", lambda i, w: calls.append(1) or real(i, w))
    sources.ingest_all(idx)
    assert calls == []                              # nothing changed: nothing is read
    monkeypatch.setattr(ng, "version", ng.version + 1)
    sources.ingest_all(idx)
    assert calls == [1]


def test_later_sources_are_read_again_when_an_earlier_one_changes(tmp_path):
    """A facts file points at a Go function that only code-review-graph knows. When the graph is rebuilt
    its files get new ids, so the facts have to be read again or they would point at nothing."""
    from test_layers_chat_docs import GO_REPO, make_crg_db
    root = write_tree(tmp_path / "billing", GO_REPO)
    db = os.path.join(root, ".code-review-graph", "graph.db")
    make_crg_db(db, root)
    write_facts(root, "calls", {"usages": [{"path": "web/app.ts", "line": 1, "in": "start",
                                             "target_path": "svc/handler.go", "target": "chargeCard"}]})
    idx = build(root)
    assert sources.ingest_all(idx) == "scan+crg+facts"
    assert "web/app.ts" in Engine([idx]).usages("chargeCard")
    os.utime(db, (time.time() + 5, time.time() + 5))             # the graph was rebuilt
    sources.ingest_all(idx)
    assert "web/app.ts" in Engine([idx]).usages("chargeCard")


def test_a_snapshot_keeps_the_text_of_files_a_source_added(tmp_path):
    import shutil
    root = write_tree(tmp_path / "shop", NG)
    idx = Index(root, index_path(root))
    idx.set_meta("snapshot", "1")
    idx.snapshot = True
    idx.build()
    sources.ingest_all(idx)
    shutil.rmtree(root)
    out = Engine([idx]).usages("CardComponent")
    assert "list.component.html:4" in out and "<app-card" in out


# ── input that is wrong, hostile or out of step ──────────────────────
def test_no_input_file_can_stop_the_build(tmp_path):
    root = write_tree(tmp_path / "app", dict(PLAIN, **{"svc/Job.java": "class Job {}\n"}))
    folder = os.path.join(root, ".intelligraph", "facts")
    os.makedirs(folder)
    with open(os.path.join(folder, "huge.json"), "w") as f:       # a line number no integer column holds
        f.write('{"symbols": [{"path": "svc/Job.java", "name": "Job", "line": 1e999},'
                ' {"path": "svc/Job.java", "name": "Far", "line": 99999999999999999999999}]}')
    with open(os.path.join(folder, "deep.json"), "w") as f:       # nesting deeper than the parser goes
        f.write("[" * 200000)
    write_facts(root, "good", {"symbols": [{"path": "svc/Job.java", "name": "Job", "line": 1}]})
    with open(os.path.join(root, "graph.json"), "w") as f:        # a graphify file that is not one
        f.write('["not", "a", "graph"]')
    ws = Workspace(root, use_config=False)
    ws.build()
    idx = ws.indexes[0]
    assert "build failed" not in ws.status() and "ready" in ws.status()
    st = sources.stats_of(idx, "facts")
    assert "good" in st["sources"] and any("deep.json" in s for s in st["skipped"])
    assert "error" in sources.stats_of(idx, "graphify")
    assert "svc/Job.java" in Engine([idx]).find("Job")
    assert "run" in Engine([idx]).usages("makeShape")              # the reader's own facts are untouched


def test_a_facts_file_that_fails_half_way_leaves_nothing(tmp_path):
    root = write_tree(tmp_path / "app", dict(PLAIN, **{"svc/Job.java": "class Job {}\n"}))
    folder = os.path.join(root, ".intelligraph", "facts")
    os.makedirs(folder)
    with open(os.path.join(folder, "half.json"), "w") as f:
        f.write('{"symbols": [{"path": "svc/Job.java", "name": "Job", "line": 1},'
                ' {"path": "svc/Job.java", "name": "\\ud800", "line": 2}]}')
    idx = build(root)
    sources.ingest_all(idx)
    c = idx.conn()
    st = sources.stats_of(idx, "facts")
    if st.get("skipped"):                                          # refused: then nothing of it may stay
        assert c.execute("SELECT COUNT(*) FROM symbols WHERE layer='half'").fetchone()[0] == 0
        assert c.execute("SELECT COUNT(*) FROM files WHERE path='svc/Job.java'").fetchone()[0] == 0
        assert c.execute("SELECT COUNT(*) FROM layer_files").fetchone()[0] == 0
    import shutil
    shutil.rmtree(folder)
    sources.ingest_all(idx)
    assert c.execute("SELECT COUNT(*) FROM symbols WHERE layer != 'scan'").fetchone()[0] == 0
    assert c.execute("SELECT COUNT(*) FROM files WHERE path='svc/Job.java'").fetchone()[0] == 0
    assert c.execute("SELECT COUNT(*) FROM layer_files").fetchone()[0] == 0


def test_a_file_two_sources_know_stays_until_both_let_go(tmp_path):
    root = write_tree(tmp_path / "shop", NG)
    # a facts file names the template too, and a file that the reader will read later
    write_facts(root, "notes", {"symbols": [
        {"path": "src/app/list/list.component.html", "name": "listTemplate", "line": 1},
        {"path": "src/later.ts", "name": "Later", "line": 1}]})
    idx = build(root)
    sources.ingest_all(idx)
    eng = Engine([idx])
    assert "list.component.html:4" in eng.usages("CardComponent")
    # the facts file changes: its facts are read again, the template and its uses stay
    write_facts(root, "notes", {"symbols": [{"path": "src/app/list/list.component.html", "name": "other", "line": 2}]})
    sources.ingest_all(idx)
    assert "list.component.html:4" in eng.usages("CardComponent")
    c = idx.conn()
    assert c.execute("SELECT COUNT(*) FROM refs WHERE file_id NOT IN (SELECT id FROM files)").fetchone()[0] == 0
    # the reader takes a file over that a source had named first: a later re-read of the source leaves it whole
    write_facts(root, "notes", {"symbols": [{"path": "src/later.ts", "name": "Later", "line": 1}]})
    sources.ingest_all(idx)
    with open(os.path.join(root, "src", "later.ts"), "w") as f:
        f.write('import { makeThing } from "./app/page.component";\nexport const later = 1;\n')
    idx.build()
    sources.ingest_all(idx)
    fid = c.execute("SELECT id FROM files WHERE path='src/later.ts'").fetchone()[0]
    before = c.execute("SELECT COUNT(*) FROM imports WHERE file_id=?", (fid,)).fetchone()[0]
    assert before == 1
    os.remove(os.path.join(root, ".intelligraph", "facts", "notes.json"))
    sources.ingest_all(idx)
    assert c.execute("SELECT COUNT(*) FROM imports WHERE file_id=?", (fid,)).fetchone()[0] == 1
    assert c.execute("SELECT COUNT(*) FROM fterms WHERE file_id=?", (fid,)).fetchone()[0] > 0
    assert c.execute("SELECT COUNT(*) FROM files WHERE path='src/later.ts'").fetchone()[0] == 1


def test_template_uses_survive_a_rename_and_a_quiet_edit(tmp_path):
    root = write_tree(tmp_path / "shop", NG)
    old = time.time() - 5000
    for folder, _dirs, names in os.walk(root):
        for n in names:
            os.utime(os.path.join(folder, n), (old, old))
    idx = build(root)
    sources.ingest_all(idx)
    eng = Engine([idx])
    # renamed with its time kept, like `mv` does
    card = os.path.join(root, "src", "app", "card")
    os.rename(os.path.join(card, "card.component.ts"), os.path.join(card, "tile.component.ts"))
    with open(os.path.join(root, "src", "app", "app.module.ts")) as f:
        text = f.read()
    with open(os.path.join(root, "src", "app", "app.module.ts"), "w") as f:
        f.write(text.replace("./card/card.component", "./card/tile.component"))
    idx.build()
    sources.ingest_all(idx)
    out = eng.usages("CardComponent")
    assert "list.component.html:4" in out
    assert "tile.component.ts" in eng.find("app-card") and "card.component.ts" not in eng.find("app-card")
    # an edit that leaves the file older than the newest one in the repository
    tip = os.path.join(root, "src", "app", "shared", "tooltip.directive.ts")
    with open(tip) as f:
        text = f.read()
    with open(tip, "w") as f:
        f.write(text.replace("[appTooltip], button[appHint]", "[appBubble]"))
    os.utime(tip, (old + 60, old + 60))
    idx.build()
    sources.ingest_all(idx)
    assert not [r for r in layers_of(idx, "ng") if r[3] == "TooltipDirective"]
    # a template that is written after its component was read
    with open(os.path.join(root, "src", "app", "extra.component.ts"), "w") as f:
        f.write('import { Component } from "@angular/core";\n'
                '@Component({ selector: "app-extra", templateUrl: "./extra.component.html" })\n'
                'export class ExtraComponent {}\n')
    idx.build()
    sources.ingest_all(idx)
    assert "extra.component.html" not in eng.usages("CardComponent")
    with open(os.path.join(root, "src", "app", "extra.component.html"), "w") as f:
        f.write("<app-card></app-card>\n")
    idx.build()
    sources.ingest_all(idx)
    assert "src/app/extra.component.html:1" in eng.usages("CardComponent")


def test_a_template_path_cannot_leave_the_repository(tmp_path):
    outside = tmp_path / "secret.html"
    outside.write_text("<app-card secret-attr></app-card>\n")
    (tmp_path / "notes.txt").write_text("<app-card></app-card>\n")
    files = dict(NG)
    for i, url in enumerate(("..\\\\..\\\\..\\\\secret.html", "../../../secret.html", "../../../notes.txt",
                             str(outside).replace("\\", "/"))):
        files[f"src/app/x{i}.component.ts"] = (
            'import { Component } from "@angular/core";\n'
            f'@Component({{ selector: "app-x{i}", templateUrl: "{url}" }})\n'
            f'export class X{i}Component {{}}\n')
    root = write_tree(tmp_path / "shop", files)
    idx = build(root)
    sources.ingest_all(idx)
    c = idx.conn()
    assert not [r[0] for r in c.execute("SELECT path FROM files") if "secret" in r[0] or "notes.txt" in r[0]]
    assert not [r[0] for r in c.execute("SELECT data FROM source_cache") if "secret-attr" in (r[0] or "")]
    assert not [r for r in layers_of(idx, "ng") if "secret" in r[0] or "notes" in r[0]]
    assert "list.component.html:4" in Engine([idx]).usages("CardComponent")


def test_hostile_templates_and_decorators_are_read_in_linear_time():
    t = time.time()
    assert source_angular.template_uses("<!-- x " * 60000 + "<app-card>") == []
    assert source_angular.read_declarations("@Pipe({ name: 'x' \n" * 40000) == []
    source_angular.template_uses("<a " + "b " * 200000)
    source_angular.template_uses("{{ " * 100000 + "<app-card>")
    source_angular.template_uses('<a b="' * 50000)
    assert time.time() - t < 5


def test_template_variables_and_expressions_are_not_uses():
    uses = source_angular.template_uses(
        '<input #search [value]="q" @fade>\n'
        '<p>{{ a <b ? first : second }}</p>\n'
        '<app-card *ngIf="open" [title]="t"></app-card>\n')
    names = {(how, name) for _l, how, name, _t in uses}
    assert ("attr", "search") not in names and ("attr", "fade") not in names
    assert ("el", "b") not in names and ("attr", "first") not in names
    assert ("el", "app-card") in names and ("attr", "ngIf") in names and ("attr", "title") in names
    assert [l for l, how, name, _t in uses if name == "app-card"] == [3]


def test_a_name_used_as_element_and_attribute_still_resolves(tmp_path):
    files = dict(NG)
    files["src/app/card/card.component.ts"] = files["src/app/card/card.component.ts"].replace(
        'selector: "app-card"', 'selector: "app-card, [app-card]"')
    root = write_tree(tmp_path / "shop", files)
    idx = build(root)
    sources.ingest_all(idx)
    eng = Engine([idx])
    assert "list.component.html:4" in eng.usages("app-card")
    assert eng.usages("app-card") == eng.usages("CardComponent")


def test_a_converted_snapshot_keeps_what_sources_added(tmp_path):
    import shutil
    root = write_tree(tmp_path / "shop", NG)
    db = str(tmp_path / "snap.db")
    idx = Index(root, db, name="shop", snapshot=True)
    idx.build()
    sources.ingest_all(idx)
    idx.conn().execute("UPDATE meta SET value='3' WHERE key='schema'")      # as if an older version wrote it
    idx.conn().commit()
    idx.close()
    shutil.rmtree(root)
    again = Index(root, db, name="shop")
    out = Engine([again]).usages("CardComponent")
    assert "list.component.html:4" in out and "<app-card" in out             # the line and its text
    c = again.conn()
    assert c.execute("SELECT COUNT(*) FROM layer_files WHERE layer='ng'").fetchone()[0] == 2
    assert c.execute("SELECT COUNT(*) FROM layer_files WHERE file_id NOT IN (SELECT id FROM files)").fetchone()[0] == 0
