"""The auto-documenter: what a model writes is checked, cached and only redone when code changes."""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from conftest import write_tree      # noqa: E402

from intelligraph import docs        # noqa: E402
from intelligraph.index import Index  # noqa: E402

TREE = {
    "README.md": "# shop\n\nA tiny shop used to test the documentation generator.\n",
    "src/money/format.ts": (
        "/** Formats cents as a price. */\n"
        "export function fmt(cents: number) {\n  return (cents / 100).toFixed(2)\n}\n"
        "export function parse(text: string) {\n  return Math.round(parseFloat(text) * 100)\n}\n"),
    "src/cart/cart.ts": (
        "import { fmt } from '../money/format'\n"
        "export class Cart {\n  items: number[] = []\n  add(cents: number) { this.items.push(cents) }\n"
        "  total() { return fmt(this.items.reduce((a, b) => a + b, 0)) }\n}\n"),
}


class FakeModel:
    """Answers like a small model would: right format, one invented name per reply."""
    model = "fake-small"

    def __init__(self):
        self.calls = []

    def complete(self, messages, max_tokens=700, temperature=0.1):
        system, user = messages[0]["content"], messages[1]["content"]
        self.calls.append(user)
        if system == docs.API_PROMPT:
            return "parse: Turns a price string into whole cents.\nfmt: ?\nsendInvoice: Emails the invoice."
        if "architecture" in system:
            return ("SUMMARY: The code is split into a cart and a money module.\n"
                    "- `src/cart` builds totals and imports from `src/money`.\n"
                    "- `src/billing` charges the customer.")
        if "MODULE src/money" in user:
            return ("**PURPOSE:** Converts between cents and price text.\n"
                    "1. `fmt` divides by 100 and keeps two decimals.\n"
                    "2. `parse` does the reverse with `Math.round`.\n"
                    "3. It stores prices with `saveToDatabase`.")
        return "PURPOSE: Holds the shopping cart.\n- `Cart` keeps item prices and `total` formats their sum."


def build(tmp_path):
    repo = write_tree(tmp_path / "shop", TREE)
    idx = Index(repo, str(tmp_path / "shop.db"), name="shop")
    idx.build()
    return repo, idx


def test_without_a_model_every_module_still_gets_a_purpose(tmp_path):
    repo, idx = build(tmp_path)
    out = str(tmp_path / "out")
    files = docs.generate(idx, out)
    readme = open(files[0], encoding="utf-8").read()
    assert "| [`src/money`](modules/src__money.md) | 1 | Defines `fmt`, `parse`" in readme
    assert files.report["model_calls"] == 0


def test_model_text_is_kept_only_where_the_listing_supports_it(tmp_path):
    repo, idx = build(tmp_path)
    out = str(tmp_path / "out")
    llm = FakeModel()
    files = docs.generate(idx, out, llm=llm)
    page = open(os.path.join(out, "modules", "src__money.md"), encoding="utf-8").read()
    assert "Converts between cents and price text." in page
    assert "`fmt` divides by 100" in page and "`Math.round`" in page
    assert "saveToDatabase" not in page                     # invented name: the statement is dropped
    assert "Turns a price string into whole cents." in page  # undocumented export gets its line
    assert "sendInvoice" not in page
    readme = open(files[0], encoding="utf-8").read()
    assert "## Architecture" in readme and "`src/cart` builds totals" in readme
    assert "src/billing" not in readme
    assert files.report["dropped_statements"] == 2
    assert sorted(files.report["written"]) == ["src/cart", "src/money"]


def test_second_run_calls_the_model_only_for_changed_modules(tmp_path):
    repo, idx = build(tmp_path)
    out = str(tmp_path / "out")
    docs.generate(idx, out, llm=FakeModel())
    again = FakeModel()
    files = docs.generate(idx, out, llm=again)
    assert again.calls == [] and sorted(files.report["reused"]) == ["src/cart", "src/money"]

    with open(os.path.join(repo, "src/cart/cart.ts"), "a", encoding="utf-8") as f:
        f.write("export function emptyCart() {\n  return new Cart()\n}\n")
    idx.build()
    assert docs.stale_modules(idx, out) == {"stale": ["src/cart"], "missing": []}
    # without a model the old text stays, marked as older than the code
    files = docs.generate(idx, out)
    page = open(os.path.join(out, "modules", "src__cart.md"), encoding="utf-8").read()
    assert "Holds the shopping cart." in page and "changed after that text was written" in page
    third = FakeModel()
    files = docs.generate(idx, out, llm=third)
    assert files.report["written"] == ["src/cart"] and files.report["reused"] == ["src/money"]
    assert all("MODULE src/money" not in c for c in third.calls)
    assert docs.stale_modules(idx, out) == {"stale": [], "missing": []}
    assert json.load(open(os.path.join(out, docs.CACHE_FILE)))["modules"]["src/cart"]["model"] == "fake-small"


def test_listing_shown_to_the_model_respects_the_context_window(tmp_path):
    repo, idx = build(tmp_path)
    big = {f"src/big/f{i}.ts": "".join(
        f"export function fn{i}_{j}(a: number) {{\n  const x = a + {j}\n  return x * 2\n}}\n" for j in range(12))
        for i in range(30)}
    write_tree(tmp_path / "shop", big)
    idx.build()
    for ctx in (4096, 8192, 32768):
        sheet = docs._Module(idx, "src/big").fact_sheet(docs.sheet_budget(ctx))
        assert docs.est_tokens(sheet) <= max(docs.sheet_budget(ctx), 1500), ctx
    assert docs.sheet_budget(4096) < docs.sheet_budget(8192) <= docs.sheet_budget(200000) == 2600


def test_reply_formats_small_models_actually_produce():
    sheet = "MODULE m\n- run (function) a.ts:1\n- stop (function) a.ts:9\n"
    for raw in ("PURPOSE: Runs things.\n- `run` starts.\n- `stop` ends it all.",
                "**Purpose**: Runs things.\n\n* `run` starts.\n* `stop` ends it all.",
                "Purpose - Runs things.\n1) `run` starts.\n2) `stop` ends it all.",
                "<think>hm</think>PURPOSE: Runs things.\n- `run` starts.\n- `stop` ends it all.\n```"):
        from intelligraph.chat import strip_reasoning
        got = docs.parse_brief(strip_reasoning(raw), sheet)
        assert got["purpose"] == "Runs things." and len(got["how"]) == 2, raw
    got = docs.parse_brief("PURPOSE: Uses `launchMissiles` to run. It also has `run`.\n- calls startEngine first", sheet)
    assert got["purpose"] == "It also has `run`." and got["how"] == [] and len(got["dropped"]) == 2


def test_reply_shapes_seen_from_a_small_qwen_are_understood():
    # Qwen 3.5 9B copied the placeholder of an earlier prompt literally: "NAME: persist: ..."
    shown = "### persist\nexport const persist = impl\nwindow.localStorage\n### devtools\n__REDUX_DEVTOOLS_EXTENSION__\n"
    raw = ("NAME: persist: persists state to localStorage with merge and versioning\n"
           "### devtools: enables Redux DevTools extension integration\n"
           "- `redux`: dispatches through `inventedHelper`\n"
           "combine: ?")
    got, dropped = docs.parse_api_lines(raw, ["persist", "devtools", "redux", "combine"], shown)
    assert got == {"persist": "persists state to localStorage with merge and versioning",
                   "devtools": "enables Redux DevTools extension integration"}
    assert len(dropped) == 1 and "inventedHelper" in dropped[0]
    # an ordinary word with a capital inside is not an invented code name; a `ticked` name must be exact
    words = set(docs._WORD.findall(shown))
    assert docs._unknown_names("Works in plain JavaScript and with the DevTools panel.", words, shown) == []
    assert docs._unknown_names("Calls `devtoolsImpl` and FooBarBaz.", words, shown) == ["devtoolsImpl", "FooBarBaz"]
    assert "NAME" not in docs.API_PROMPT
    # "read/write" is prose; a path under a listed directory that does not exist is still caught
    sheet = "MODULE src/middleware\n- persist.ts\nIMPORTS FROM\n- src/vanilla: shallow\n"
    words = set(docs._WORD.findall(sheet))
    assert docs._unknown_names("Provides JSON read/write methods.", words, sheet) == []
    assert docs._unknown_names("Saves through src/server on the client/server boundary.", words, sheet) == ["src/server"]


def test_most_used_table_borrows_checked_model_lines_and_has_no_empty_column(tmp_path):
    tree = dict(TREE)
    tree["src/money/format.ts"] = tree["src/money/format.ts"].replace("/** Formats cents as a price. */\n", "")
    tree["src/cart/a.ts"] = "import { parse, fmt } from '../money/format'\nexport const a = parse('1') + fmt(1).length\n"
    tree["src/cart/b.ts"] = "import { parse, fmt } from '../money/format'\nexport const b = parse('2') + fmt(2).length\n"
    repo = write_tree(tmp_path / "shop", tree)
    idx = Index(repo, str(tmp_path / "shop.db"), name="shop")
    idx.build()

    plain = str(tmp_path / "plain")
    docs.generate(idx, plain)
    page = open(os.path.join(plain, "README.md")).read()
    assert "| Symbol | Kind | Defined at | Used in |\n" in page and "Notes" not in page

    out = str(tmp_path / "out")
    docs.generate(idx, out, llm=FakeModel())
    page = open(os.path.join(out, "README.md")).read()
    row = next(ln for ln in page.splitlines() if ln.startswith("| `parse`"))
    assert "Turns a price string into whole cents." in row
    assert "sendInvoice" not in page
