"""Areas: the repository's parts worked out from the index, the list `map areas` shows, and the
chat step that lets the model pick from it for a question that names no code."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from conftest import write_tree      # noqa: E402

from intelligraph import areas, chat, sources        # noqa: E402
from intelligraph.index import ROLE_SIDE, ROLE_SOURCE, Index, file_role      # noqa: E402
from intelligraph.query import Engine                # noqa: E402

FEATURES = ("billing", "importer", "autofill", "reports", "vault", "generator")


def shop_tree(extra=None) -> dict:
    """Six features, each spread over three places of the tree the way a real monorepo spreads them,
    all of them using one logger."""
    tree = {"libs/core/log.ts": "export function logIt(m: string) { return m }\n"}
    for f in FEATURES:
        cap = f.capitalize()
        for i in range(8):
            tree[f"libs/{f}/src/model{i}.ts"] = (
                "import { logIt } from '../../core/log'\n"
                f"export class {cap}Model{i} {{ id = {i} }}\n"
                f"export function make{cap}{i}() {{ logIt('x'); return new {cap}Model{i}() }}\n")
            tree[f"apps/web/src/{f}/page{i}.ts"] = (
                f"import {{ make{cap}{i}, {cap}Model{i} }} from '../../../../libs/{f}/src/model{i}'\n"
                "import { logIt } from '../../../../libs/core/log'\n"
                f"export function show{cap}{i}(m: {cap}Model{i}) {{ logIt('y'); return make{cap}{i}() }}\n")
            tree[f"apps/cli/src/{f}/cmd{i}.ts"] = (
                f"import {{ make{cap}{i} }} from '../../../../libs/{f}/src/model{i}'\n"
                f"export function run{cap}{i}() {{ return make{cap}{i}() }}\n")
    tree.update(extra or {})
    return tree


def build(tmp_path, tree=None, name="shop"):
    repo = write_tree(tmp_path / name, tree or shop_tree())
    idx = Index(repo, str(tmp_path / f"{name}.db"), name=name)
    idx.build()
    sources.ingest_all(idx)
    return idx


def test_grouping_is_by_references_and_always_the_same():
    edges = {}
    for group in ("abc", "xyz"):
        for a in group:
            for b in group:
                if a < b:
                    edges[(a, b)] = 3.0
    edges[("c", "x")] = 0.2                                  # one thin link between the two
    got = sorted(areas.louvain(list("abcxyz") + ["alone"], edges))
    assert got == [["a", "b", "c"], ["alone"], ["x", "y", "z"]]
    assert sorted(areas.louvain(list("zyxcba") + ["alone"], dict(reversed(list(edges.items()))))) == got
    assert areas.louvain([], {}) == [] and areas.louvain(["a"], {}) == [["a"]]


def test_a_feature_spread_over_the_tree_becomes_one_area(tmp_path):
    idx = build(tmp_path)
    found = areas.load(idx)
    assert len(found) == len(FEATURES)
    for a in found:
        folders = [f for f, _n in a["folders"]]
        feature = next(f for f in FEATURES if f in a["name"])
        # the library, the web pages and the commands of one feature, and nothing of another
        assert sorted(folders) == sorted([f"libs/{feature}", f"apps/web/src/{feature}", f"apps/cli/src/{feature}"])
        assert a["files"] == 24 and a["keys"] and all(feature in k.lower() for k in a["keys"])
    assert not any("core" in f for a in found for f, _n in a["folders"])      # the logger glues nothing together
    assert "areas" in idx.meta("layers") and sources.stats_of(idx, "areas")["areas"] == len(FEATURES)


def test_small_repositories_get_no_areas(tmp_path):
    idx = build(tmp_path, {f"src/f{i}.ts": f"export const v{i} = {i}\n" for i in range(30)}, "tiny")
    assert areas.load(idx) == [] and "areas" not in idx.meta("layers")
    eng = Engine([idx])
    assert "no areas" in eng.map("areas") and "map areas" not in eng.map("")


def test_map_lists_the_areas_and_fits_the_answer_limit(tmp_path):
    idx = build(tmp_path)
    eng = Engine([idx])
    assert f"parts by feature: {len(FEATURES)} → map areas" in eng.map("")
    out = eng.map("areas")
    lines = out.splitlines()
    assert lines[0].startswith("areas of shop") and len(lines) == len(FEATURES) + 2
    assert any(l.startswith("1. ") and "libs/" in l and "apps/web/src/" in l for l in lines)
    short = eng._map_areas(max_tokens=60)                    # no room: fewer folders per line, never a cut list
    assert len(short.splitlines()) == len(lines) and len(short) < len(out)
    # a real folder of that name is still a folder
    idx2 = build(tmp_path, shop_tree({"areas/readme.ts": "export const x = 1\n"}), "shop2")
    assert "areas/" in Engine([idx2]).map("areas").splitlines()[0]


def test_areas_follow_the_files_not_every_edit(tmp_path, monkeypatch):
    idx = build(tmp_path)
    calls = []
    real = areas.build
    monkeypatch.setattr(areas, "build", lambda i: calls.append(1) or real(i))
    path = os.path.join(idx.root, "libs/billing/src/model0.ts")
    with open(path, "a") as f:
        f.write("// a comment\n")
    idx.build()
    sources.ingest_all(idx)
    assert calls == []                                       # an edit inside a file regroups nothing
    write_tree(idx.root, {f"libs/search/src/s{i}.ts": f"export const s{i} = {i}\n" for i in range(9)})
    idx.build()
    sources.ingest_all(idx)
    assert calls == [1] and any("search" in a["name"] for a in areas.load(idx))
    monkeypatch.setenv("INTELLIGRAPH_SOURCES", "-areas")
    sources.ingest_all(idx)
    assert areas.load(idx) == [] and "areas" not in idx.meta("layers")


def test_folders_called_tools_or_migrations_are_product_code_unless_at_the_top():
    for path in ("libs/tools/send/src/send.service.ts", "src/vs/workbench/contrib/chat/common/tools/runTool.ts",
                 "libs/state/src/state-migrations/migrations/12-move-settings.ts", "packages/db/migrations/up.ts"):
        assert file_role(path) == ROLE_SOURCE, path
    for path in ("tools/build/release.ts", "Tools/gen.py", "app/migrations/0001_initial.py", "db/migrations/001_users.sql",
                 "scripts/x.js", "examples/a.ts", "src/vite.config.ts", "docs/guide.md"):
        assert file_role(path) == ROLE_SIDE, path


class FakeLLM:
    def __init__(self, *replies):
        self.replies, self.calls, self.temperatures = list(replies), [], []

    def chat(self, messages, max_tokens=0, temperature=0.1, extra=None):
        self.calls.append(messages)
        self.temperatures.append(temperature)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return {"text": reply, "finish": "stop", "usage": {}}


READING = "KIND: explain\nNAMES: none\nSEARCH: none"
QUESTION = "where do customers get charged every month"


def number_of(found, word):
    return next(k for k, a in enumerate(found, 1) if word in a["name"])


def test_the_model_picks_areas_for_a_question_that_names_no_code(tmp_path):
    idx = build(tmp_path)
    eng = Engine([idx])
    found = eng.areas()
    n = number_of(found, "billing")
    llm = FakeLLM(READING, f"{n}, 99, {n}, banana")
    ev, _ = chat.gather(eng, QUESTION, llm)
    asked = llm.calls[-1][0]["content"]
    assert asked.startswith("These are the parts of a code repository:\n1. ") and QUESTION in asked
    assert llm.temperatures[-1] == 0.0                     # the same question picks the same parts every time
    assert ev.text.startswith(chat.MAP_HEAD) and ev.areas == [found[n - 1]["name"]]
    block = ev.text.split("\n\n")[0]
    assert "libs/billing" in block and "Key names:" in block and block.count("\n- ") == 1
    assert ev.tokens == chat.est_tokens(ev.text)
    # the block takes its room from the rest of the evidence, which keeps at least 300 tokens
    three = f"{n}, {number_of(found, 'vault')}, {number_of(found, 'reports')}"
    roomy, _ = chat.gather(eng, QUESTION, FakeLLM(READING, three))
    small, _ = chat.gather(eng, QUESTION, FakeLLM(READING, three), budget_tokens=420)
    assert small.text.startswith(chat.MAP_HEAD) and len(small.areas) == 3
    block = chat.est_tokens(small.text.split("\n\n")[0])
    assert small.tokens <= roomy.tokens and small.tokens <= block + 310


def test_no_pick_when_the_subject_is_known_or_the_call_is_no_use(tmp_path, monkeypatch):
    idx = build(tmp_path)
    eng = Engine([idx])
    for q, history in (("who uses makeBilling3", None), ("what does BillingModel2 do", None),
                       ("what is in libs/billing/src/model1.ts", None),
                       ("and where is it used", [{"role": "user", "content": "what does makeBilling3 do"}])):
        llm = FakeLLM()
        ev, _ = chat.gather(eng, q, llm, history)
        assert llm.calls == [] and chat.MAP_HEAD not in ev.text, q
    # a name that is nowhere: the answer is "it does not exist", not a guess at where it might be
    llm = FakeLLM("KIND: explain\nNAMES: render quantum flux\nSEARCH: render quantum flux")
    ev, _ = chat.gather(eng, "wher is render quantum flux definde", llm)
    assert ev.text.startswith("NOT FOUND") and chat.MAP_HEAD not in ev.text and len(llm.calls) == 1
    ev, _ = chat.gather(eng, "what does renderQuantumFlux return", FakeLLM())
    assert ev.text.startswith("NOT FOUND") and ev.absent_name and chat.MAP_HEAD not in ev.text
    # an ordinary word that is nowhere ("postgres", "shopper") may be the asker's word for something that
    # is here: the parts are shown, and that the word is nowhere is still said
    llm = FakeLLM("KIND: explain\nNAMES: none\nSEARCH: postgresql connection, database driver", "2")
    ev, _ = chat.gather(eng, "how do we talk to postgres here", llm)
    assert ev.text.startswith(chat.MAP_HEAD) and '\n\nNOT FOUND: "postgres"' in ev.text
    # not about the code at all
    llm = FakeLLM("KIND: other\nNAMES: none\nSEARCH: none")
    ev, _ = chat.gather(eng, "whats the weather like in tel aviv today", llm)
    assert ev.intent == "other" and len(llm.calls) == 1
    # the model answers nothing usable, or the server fails: the evidence is what it was
    plain = chat.build_evidence(eng, QUESTION, plan={"kind": "explain"}).text
    for reply in ("none of them", "", chat.LLMError("down", 503)):
        ev, _ = chat.gather(eng, QUESTION, FakeLLM(READING, reply))
        assert ev.text == plain and ev.areas == []
    # switched off
    monkeypatch.setenv("INTELLIGRAPH_CHAT_AREAS", "0")
    llm = FakeLLM(READING)
    ev, _ = chat.gather(eng, QUESTION, llm)
    assert len(llm.calls) == 1 and chat.MAP_HEAD not in ev.text


def test_ordinary_words_that_resemble_a_name_do_not_settle_the_subject(tmp_path):
    tree = shop_tree({"libs/billing/src/invoice.ts": (
        "export class InvoicePreview {\n  passwordManager = 1\n  members = 2\n}\n"
        "export const api = 1\n")})
    idx = build(tmp_path, tree)
    eng = Engine([idx])
    for q in ("where is the code that reads files from another password manager",
              "which part lets a company manage its members",
              "where is the product for storing API keys"):
        ev = chat.build_evidence(eng, q)
        assert not ev.named_surely and chat.wants_areas(q, ev), q
    for q in ("what is InvoicePreview.passwordManager", "where is make billing 3 defined", "what does `api` hold"):
        ev = chat.build_evidence(eng, q)
        assert ev.named_surely and not chat.wants_areas(q, ev), q


def test_a_window_too_small_for_the_list_gets_fewer_folders_or_no_pick(tmp_path):
    idx = build(tmp_path)
    found = Engine([idx]).areas()
    llm = FakeLLM("1")
    assert chat.pick_areas(llm, QUESTION, found, 8192) == [found[0]]
    assert "apps/web/src/" in llm.calls[0][0]["content"] and "apps/cli/src/" in llm.calls[0][0]["content"]
    one = chat.est_tokens(areas.menu(found, 1))
    llm = FakeLLM("1")
    chat.pick_areas(llm, QUESTION, found, int(one / 0.45) + 10)          # room for one folder a line
    listed = llm.calls[0][0]["content"].split("A developer asks")[0]
    assert listed.count("apps/") + listed.count("libs/") == len(found)
    llm = FakeLLM("1")
    assert chat.pick_areas(llm, QUESTION, found, 20) == [] and llm.calls == []


def test_one_folder_to_name_an_area_by():
    def area(*folders):
        return {"folders": [[f, 10 - k] for k, f in enumerate(folders)]}
    assert areas.root(area("feature-libs/asm/core", "feature-libs/asm/components", "feature-libs/asm/root")) == "feature-libs/asm"
    assert areas.root(area("libs/billing")) == "libs/billing"
    # what they share says nothing: the largest folder
    assert areas.root(area("libs/common/src/vault", "libs/common/src/auth")) == "libs/common/src/vault"
    assert areas.root(area("libs/send", "apps/web/send")) == "libs/send"
    assert areas.root({"folders": []}) == ""


def test_an_answer_that_leaves_the_picked_folders_out_gets_them_added(tmp_path):
    idx = build(tmp_path)
    eng = Engine([idx])
    found = eng.areas()
    n = number_of(found, "billing")
    folder = areas.root(found[n - 1])
    reading = "KIND: explain\nNAMES: none\nSEARCH: charge, monthly"
    # the model says the repository has nothing on it: where to look is not left to the model
    llm = FakeLLM(reading, str(n), "The evidence does not contain code for this.")
    res = chat.answer(eng, QUESTION, llm)
    assert res["answer"].endswith(f"Where to look, picked from the map of the repository: `{folder}`.")
    assert chat.MAP_RULE in llm.calls[-1][0]["content"]           # the answering model was told what the MAP is
    # the model names the folder itself: nothing is added - also when it names only one of several picked
    llm = FakeLLM(reading, str(n), f"Customers are charged in `{folder}/src/charge.ts`.")
    assert "picked from the map" not in chat.answer(eng, QUESTION, llm)["answer"]
    other = next(k for k in range(1, len(found) + 1) if k != n)
    llm = FakeLLM(reading, f"{other}, {n}", f"Customers are charged in `{folder}`.")
    res = chat.answer(eng, QUESTION, llm)
    assert len(res["areas"]) == 2 and "picked from the map" not in res["answer"]
    # no parts were picked: no rule about them, nothing added
    llm = FakeLLM("makeBilling3 builds a bill.")
    res = chat.answer(eng, "what does makeBilling3 do", llm)
    assert chat.MAP_RULE not in llm.calls[-1][0]["content"] and "picked from the map" not in res["answer"]

