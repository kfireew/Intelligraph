import os
import time

from conftest import write_tree
from intelligraph.index import Index
from intelligraph.query import Engine
from intelligraph.workspace import Workspace


def make(root, tmp_path, name=None, **kw):
    idx = Index(root, str(tmp_path / f"{name or os.path.basename(root)}.db"), name or "", **kw)
    idx.build()
    return idx


def test_index_resolves_barrels_and_counts_refs(shapes_repo, tmp_path):
    idx = make(shapes_repo, tmp_path)
    c = idx.conn()
    unresolved = c.execute("SELECT spec FROM imports WHERE target IS NULL").fetchall()
    assert unresolved == []
    row = c.execute("SELECT nrefs, nfiles FROM symbols WHERE qname='ShapeKind'").fetchone()
    assert row["nfiles"] == 3 and row["nrefs"] >= 6          # kinds.ts, geometry.ts, the test
    flagged = c.execute("SELECT COUNT(*) FROM refs WHERE to_name='ShapeKind' AND flags=1").fetchone()[0]
    assert flagged >= 4                                     # Record<>, keyof typeof, two case labels


def test_find_exact_fuzzy_words_and_text(shapes_repo, tmp_path):
    eng = Engine([make(shapes_repo, tmp_path)])
    out = eng.find("ShapeKind")
    assert out.splitlines()[1].startswith("1. ShapeKind (enum) src/kinds.ts:2-5")
    assert "2| export enum ShapeKind {" in out             # single clear winner gets a peek
    assert "SHAPE_LABELS" in eng.find("shape labels")
    assert "area (function) src/geometry.ts:9-16" in eng.find("are", kind="function")
    text = eng.find("Math.PI")                              # not a symbol: falls back to file text
    assert "src/geometry.ts:12" in text and "in area" in text
    miss = eng.find("ShapeKnid")
    assert "ShapeKind" in miss                              # typo suggestion


def test_show_symbol_range_outline(shapes_repo, tmp_path):
    eng = Engine([make(shapes_repo, tmp_path)])
    out = eng.show("area")
    assert out.startswith("area (function) src/geometry.ts:9-16")
    assert "9| export function area(kind: ShapeKind, size: number): number {" in out
    assert "used by:" in out
    rng = eng.show("src/geometry.ts:11-12")
    assert rng.splitlines()[0] == "src/geometry.ts:11-12 (in area)"
    assert rng.splitlines()[1].startswith("11|")
    small = eng.show("src/geometry.ts")
    assert "3| export interface Point {" in small, "a file of a few lines is shown whole"
    with open(os.path.join(shapes_repo, "src", "geometry.ts"), "a") as f:
        f.write("\n" * 20 + "function tail() {}\n")
    eng.indexes[0].build()
    outline = eng.show("src/geometry.ts")
    assert "interface Point" in outline and "function unused (private)" in outline
    assert "imported by" in outline and "3|" not in outline


def test_usages_groups_flags_and_hides_tests(shapes_repo, tmp_path):
    eng = Engine([make(shapes_repo, tmp_path)])
    out = eng.usages("ShapeKind")
    head = out.splitlines()[0]
    assert "in 2 files" in head and "test file" in head
    assert "must stay in sync" in out and "Record<ShapeKind, string>" in out
    assert "includes aliases: ShapeName" in out
    assert "tests/geometry.test.ts" not in out.split("tests:")[0]
    assert "tests/geometry.test.ts" in eng.usages("ShapeKind", tests=True)
    assert "none found" in eng.usages("unused")


def test_trace_tree_and_path(py_repo, tmp_path):
    eng = Engine([make(py_repo, tmp_path)])
    tree = eng.trace("Cart.checkout")
    assert "Cart.total" in tree and "total_price" in tree
    path = eng.trace("Cart.checkout", "total_price")
    assert "2 hops" in path and path.splitlines()[-1].strip().startswith("total_price shop/pricing.py:4")
    assert "no path" in eng.trace("total_price", "Cart.checkout") or "is used by" in eng.trace("total_price", "Cart.checkout")


def test_python_package_reexports_and_namespace_calls(py_repo, tmp_path):
    eng = Engine([make(py_repo, tmp_path)])
    out = eng.usages("total_price", tests=True)
    assert "shop/cart.py" in out and "tests/test_cart.py" in out   # `shop.total_price(...)` via __init__
    assert "Cart (class) shop/cart.py" in eng.find("Cart")
    assert "Checkout flow (section) README.md" in eng.find("checkout flow")


def test_map_levels(shapes_repo, tmp_path):
    eng = Engine([make(shapes_repo, tmp_path)])
    top = eng.map()
    assert top.startswith("repo shapes") and "src/ — 3 files" in top and "most used:" in top
    d = eng.map("src")
    assert "kinds.ts" in d and "ShapeKind" in d
    assert "enum ShapeKind" in eng.map("src/kinds.ts")
    assert "no file or directory" in eng.map("nope/nothing")


def test_results_follow_edits_without_rebuild(shapes_repo, tmp_path):
    idx = make(shapes_repo, tmp_path)
    eng = Engine([idx])
    assert "src/geometry.ts:9-16" in eng.show("area")
    path = os.path.join(shapes_repo, "src/geometry.ts")
    src = open(path, encoding="utf-8").read()
    with open(path, "w", encoding="utf-8") as f:
        f.write("// one\n// two\n// three\n" + src.replace("size * size\n", "size * size\n    default:\n      return 0\n", 1))
    os.utime(path, (time.time() + 5, time.time() + 5))
    assert "src/geometry.ts:12-21" in eng.show("area")             # no explicit rebuild
    out = eng.usages("ShapeKind")
    assert "src/geometry.ts:18 [member] in area: case ShapeKind.Square:" in out


def test_incremental_build_handles_new_and_deleted_files(shapes_repo, tmp_path):
    idx = make(shapes_repo, tmp_path)
    write_tree(shapes_repo, {"src/extra.ts": "import { area } from './geometry'\nexport const big = area(1 as any, 9)\n"})
    os.remove(os.path.join(shapes_repo, "tests/geometry.test.ts"))
    st = idx.build()
    assert st["scanned"] == 1 and st["removed"] == 1
    out = Engine([idx]).usages("area")
    assert "src/extra.ts" in out and "test" not in out.splitlines()[0]
    assert idx.build()["scanned"] == 0


def test_path_alias_and_external_package(editor_repo, tmp_path):
    eng = Engine([make(editor_repo, tmp_path)])
    assert "src/main.ts" in eng.usages("Toolbar")                   # '@/toolbar' via tsconfig paths
    found = eng.find("ButtonProps")
    assert "node_modules/@acme/ui-kit/dist/button.d.ts:1-4" in found and "external package '@acme/ui-kit'" in found
    uses = eng.usages("ButtonProps")
    assert "src/main.ts:11" in uses
    assert "Button (function) node_modules/@acme/ui-kit/dist/button.d.ts:5" in eng.show("Button")


def test_cross_repository_usages(shapes_repo, editor_repo, tmp_path):
    app = make(editor_repo, tmp_path, "editor")
    lib = make(shapes_repo, tmp_path, "shapes")
    eng = Engine([app, lib], primary=app)
    out = eng.usages("ShapeKind")
    assert "../shapes/src/kinds.ts:2-5" in out.splitlines()[0]
    assert "src/toolbar.ts" in out and "src/main.ts" in out          # the app's own files, relative
    assert "src/toolbar.ts:3 in ICONS" in out                        # Record<ShapeKind,…> in the *other* repo
    assert "../shapes/src/kinds.ts:3" in eng.show("../shapes/src/kinds.ts:3-4")
    top = eng.map()
    assert "other repositories" in top and "provides @acme/shapes" in top
    assert eng.find("area", repo="shapes").count("area (function)") == 1


def test_member_usages_by_name(editor_repo, tmp_path):
    eng = Engine([make(editor_repo, tmp_path)])
    out = eng.usages("Toolbar.add")
    assert "src/main.ts:7" in out and "bar.add(ShapeKind.Circle)" in out


def test_snapshot_index_survives_deleted_checkout(shapes_repo, tmp_path):
    import shutil
    idx = make(shapes_repo, tmp_path, snapshot=True)
    shutil.rmtree(shapes_repo)
    idx2 = Index(shapes_repo, idx.db_path)
    assert idx2.snapshot
    eng = Engine([idx2])
    assert "9| export function area" in eng.show("area")
    assert "src/geometry.ts:12" in eng.find("Math.PI")
    assert idx2.build()["files"] == 4                               # nothing dropped
    assert "src/geometry.ts:13 [member] in area: case ShapeKind.Square:" in eng.usages("ShapeKind")


METHOD_REPO = {
    "src/scene.ts": """
        export class Scene {
          insertAt(items: string[], index: number) { return items.length + index }
          get(id: string) { return id }
          create() { return new Scene() }
        }
    """,
    "src/store.ts": """
        export class Store {
          get(id: string) { return id }
          static create() { return new Store() }
        }
    """,
    "src/app.ts": """
        import { Scene } from './scene'
        import { Store } from './store'

        export class App {
          scene = new Scene()
          store = new Store()
          boot() {
            this.scene.get('a')
            this.store.get('b')
            return Store.create()
          }
        }
    """,
    "src/clipboard.ts": """
        import type { App } from './app'

        // never imports Scene: reaches it through a property chain
        export class Clipboard {
          constructor(private app: App) {}
          paste() {
            this.app.scene.insertAt(['x'], 0)
            const cache = new Map<string, string>()
            cache.get('k')
            return this.app.scene
              .create()
          }
        }
    """,
}


def test_method_usages_through_property_chains(tmp_path):
    root = write_tree(tmp_path / "m", METHOD_REPO)
    eng = Engine([make(root, tmp_path)])
    out = eng.usages("Scene.insertAt")
    assert "src/clipboard.ts:7" in out, "a file that never imports the class still counts"
    assert "~name" in out, "by-name matches are labelled as such"


def test_shared_method_names_are_not_guessed(tmp_path):
    root = write_tree(tmp_path / "m", METHOD_REPO)
    eng = Engine([make(root, tmp_path)])
    out = eng.usages("Scene.get")
    assert "src/app.ts:8" in out                      # this.scene.get: the receiver is named after the class
    assert "src/app.ts:9" not in out                  # this.store.get belongs to Store
    assert "clipboard.ts:9" not in out                # cache.get is a Map
    assert "also a member of" in out and "not listed" in out, "the tool says what it left out"
    created = eng.usages("Scene.create")
    assert "src/clipboard.ts:11" in created, "the reported line is the line of the call, not of the chain start"
    assert "app.ts:10" not in created, "Store.create() is a static call on another class"


MONOREPO_SAME_ALIAS = {
    "apps/shop/tsconfig.json": '{"compilerOptions": {"paths": {"~/*": ["./src/*"]}}}',
    "apps/shop/src/trpc/server.ts": "export function HydrateClient() { return 'shop' }\n",
    "apps/shop/src/page.ts": "import { HydrateClient } from '~/trpc/server'\nexport const page = HydrateClient()\n",
    "apps/admin/tsconfig.json": '{"compilerOptions": {"paths": {"~/*": ["./src/*"]}}}',
    "apps/admin/src/trpc/server.ts": "export function HydrateClient() { return 'admin' }\n",
    "apps/admin/src/page.ts": "import { HydrateClient } from '~/trpc/server'\nexport const page = HydrateClient()\n",
}


def test_the_same_alias_in_two_packages_resolves_inside_each(tmp_path):
    """Every app of a monorepo maps `~/` to its own src; an import must not land in a sibling app."""
    ws = Workspace(write_tree(tmp_path / "mono", MONOREPO_SAME_ALIAS))
    ws.build()
    for app in ("shop", "admin"):
        other = "admin" if app == "shop" else "shop"
        out = ws.engine.usages(f"apps/{app}/src/trpc/server.ts#HydrateClient")
        assert f"apps/{app}/src/page.ts:2" in out, out
        assert f"apps/{other}/src/page.ts" not in out, out


def test_find_lists_every_definition_of_a_name_defined_many_times(tmp_path):
    files = {f"apps/a{i:02d}/src/router.ts": f"export type AppRouter = {{ app: {i} }}\n" for i in range(14)}
    ws = Workspace(write_tree(tmp_path / "many", files))
    ws.build()
    out = ws.engine.find("AppRouter")
    assert "14 definitions" in out.splitlines()[0], out
    for i in range(14):
        assert f"apps/a{i:02d}/src/router.ts:1" in out, out
    assert len(out) < 1500


def test_exact_name_in_an_example_outranks_fuzzy_matches_in_source(tmp_path):
    files = {
        "packages/core/src/createTrpcReact.ts": "export function createTRPCReact() { return 1 }\n"
                                                "export type CreateTRPCReactOptions = {}\n",
        "packages/core/src/a.ts": "import { createTRPCReact } from './createTrpcReact'\nexport const a = createTRPCReact()\n",
        "packages/core/src/b.ts": "import { createTRPCReact } from './createTrpcReact'\nexport const b = createTRPCReact()\n",
        "examples/demo/src/setup.ts": "export const trpcReact = 1\n",
    }
    ws = Workspace(write_tree(tmp_path / "rank", files))
    ws.build()
    first = ws.engine.find("trpcReact").splitlines()[1]
    assert "examples/demo/src/setup.ts:1" in first, first


def test_show_names_the_files_using_a_symbol_when_they_are_few(tmp_path):
    files = {
        "src/money.ts": "export function fmt(n: number) { return n.toFixed(2) }\n",
        "src/cart.ts": "import { fmt } from './money'\n\nexport const total = (n: number) => fmt(n)\nexport const tax = (n: number) => fmt(n * 0.2)\n",
        "src/bill.ts": "import { fmt } from './money'\nexport const bill = (n: number) => fmt(n)\n",
    }
    ws = Workspace(write_tree(tmp_path / "few", files))
    ws.build()
    used = [l for l in ws.engine.show("fmt").splitlines() if l.startswith("used by:")][0]
    assert "src/cart.ts:3 (+1)" in used and "src/bill.ts:2" in used, used
