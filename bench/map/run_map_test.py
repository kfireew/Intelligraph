"""Does a map of areas give a small model better answers? Same questions, same model, different evidence.
usage: run_map_test.py <repo> <intelligraph-home> <areas-named.json> <questions.json> <out.json> [arms]
arms: A today's chat | G + areas the model picked from the list (names by rule) | F the same, names by the model
      B + areas found by word matching (names by rule) | C the same, names by the model
      D graphify's `query` output alone | E + graphify's clusters found by word matching, named by the model
F and G need PICKS=<file written by pick_areas.py>; D and E need graphify-out/ in the repository."""
import collections, copy, json, math, os, re, subprocess, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
repo, home, areas_path, q_path, out = sys.argv[1:6]
arms = (sys.argv[6] if len(sys.argv) > 6 else "ABCDE")
os.environ["INTELLIGRAPH_HOME"] = home
os.environ.setdefault("INTELLIGRAPH_LLM_URL", "http://127.0.0.1:8081/v1/chat/completions")
os.environ.setdefault("INTELLIGRAPH_LLM_MODEL", "qwen")
os.environ.setdefault("INTELLIGRAPH_CONTEXT", "8192")
os.environ.setdefault("INTELLIGRAPH_LLM_EXTRA_BODY", '{"chat_template_kwargs": {"enable_thinking": false}}')
from intelligraph import chat
from intelligraph.workspace import Workspace
from intelligraph.textutil import terms_of, query_terms, est_tokens, SYNONYMS
GRAPHIFY = os.environ.get("GRAPHIFY", "graphify")

ws = Workspace(repo, use_config=False); ws.build()
eng = ws.engine
llm = chat.LLM.from_env()
areas = json.load(open(areas_path))["areas"]
questions = json.load(open(q_path))
state = json.load(open(out)) if os.path.exists(out) else {"questions": {}}

def q_terms(q):
    ts = set(query_terms(q))
    for t in list(ts):
        ts.update(SYNONYMS.get(t, ()))
    return ts

class Matcher:
    """Rank documents (areas) for a question by shared words; a word in few documents counts more,
    a word in the name counts three times."""
    def __init__(self, docs):          # docs: [(name_text, body_text)]
        self.docs = [(set(terms_of(n)), set(terms_of(b)) | set(terms_of(n))) for n, b in docs]
        df = collections.Counter(t for _n, b in self.docs for t in b)
        self.idf = {t: math.log(1 + len(docs) / k) for t, k in df.items()}
    def top(self, q, n=3):
        ts = q_terms(q)
        scored = []
        for i, (name, body) in enumerate(self.docs):
            s = sum(self.idf.get(t, 0) * (3 if t in name else 1) for t in ts if t in body)
            if s > 0:
                scored.append((s, i))
        return [i for _s, i in sorted(scored, reverse=True)[:n]]

def body_of(a):
    return " ".join(u for u, _n in a["dirs"]) + " " + " ".join(s["name"] + " " + s["doc"] for s in a["symbols"])
m_rule = Matcher([(a["rule_name"], body_of(a)) for a in areas])
m_model = Matcher([(a["model_name"], body_of(a) + " " + a["model_does"]) for a in areas])

def area_line(a, named):
    folders = ", ".join(u.rstrip("/*") for u, _n in a["dirs"][:5])
    keys = ", ".join(s["name"] for s in a["symbols"][:5])
    head = f"{a['model_name']}: {a['model_does']}" if named else a["rule_name"]
    return f"- {head} Folders: {folders}. Key names: {keys}."

def map_block(q, named):
    m = m_model if named else m_rule
    picked = [areas[i] for i in m.top(q)]
    if not picked:
        return ""
    return "MAP - parts of this repository that may be meant by the question:\n" + "\n".join(area_line(a, named) for a in picked) + "\n\n"

# graphify's own clusters, read from its graph file
_g = None
def graphify_clusters():
    global _g
    if _g is None:
        g = json.load(open(os.path.join(repo, "graphify-out", "graph.json")))
        by = collections.defaultdict(list)
        for n in g["nodes"]:
            if n.get("community") is not None and n.get("file_type") == "code":
                by[n["community"]].append(n)
        deg = collections.Counter()
        for e in g.get("links", []):
            deg[e.get("source")] += 1; deg[e.get("target")] += 1
        cl = []
        for cid, nodes in by.items():
            if len(nodes) < 3:
                continue
            nodes.sort(key=lambda n: -deg[n["id"]])
            dirs = collections.Counter(os.path.dirname(n.get("source_file") or "") for n in nodes)
            cl.append({"id": cid, "nodes": nodes, "labels": [str(n.get("label", "")).strip("()") for n in nodes],
                       "dirs": [d for d, _k in dirs.most_common(4)]})
        _g = (cl, Matcher([("", " ".join(c["labels"][:60]) + " " + " ".join(c["dirs"])) for c in cl]))
    return _g

def graphify_block(q, store):
    cl, m = graphify_clusters()
    picked = [cl[i] for i in m.top(q)]
    if not picked:
        return ""
    if "graphify_names" not in store:
        # graphify's own naming prompt, for the clusters shown
        lines = [f"Community {c['id']}: {', '.join(c['labels'][:12])}" for c in picked]
        prompt = ("You are naming clusters in a knowledge graph. For each community below, return a concise 2-5 word "
                  "plain-language name describing what it is about (e.g. \"Order Management\", \"Payment Flow\", \"Auth Middleware\"). "
                  "Respond ONLY with a JSON object mapping the community id (as a string) to its name - no prose, no markdown fences.\n\n"
                  + "\n".join(lines))
        raw = llm.complete([{"role": "user", "content": prompt}], 120)
        try:
            store["graphify_names"] = json.loads(re.search(r"\{.*\}", raw, re.S).group(0))
        except Exception:
            store["graphify_names"] = {}
    names = store["graphify_names"]
    out_lines = []
    for c in picked:
        nm = names.get(str(c["id"]), f"Community {c['id']}")
        out_lines.append(f"- {nm}: Folders: {', '.join(c['dirs'])}. Key names: {', '.join(c['labels'][:5])}.")
    return "MAP - parts of this repository that may be meant by the question:\n" + "\n".join(out_lines) + "\n\n"

def hit(text, accept):
    low = text.lower()
    return any(a.lower() in low for a in accept)

def save():
    json.dump(state, open(out, "w"), indent=1)

# phase 1: evidence for every arm
import pickle
EVP = out + ".evidence.pkl"
evs = pickle.load(open(EVP, "rb")) if os.path.exists(EVP) else {}
PICKS = json.load(open(os.environ["PICKS"])) if os.environ.get("PICKS") else {}
for k, item in enumerate(questions):
    q = item["q"]; st = state["questions"].setdefault(q, {"accept": item["accept"]})
    if q not in evs:
        evs[q], _planned = chat.gather(eng, q, llm)
        pickle.dump(evs, open(EVP, "wb"))
    ev = evs[q]
    blocks = {"A": "", "B": map_block(q, False), "C": map_block(q, True)}
    if PICKS:
        blocks["F"] = PICKS["model_names"]["picks"][q]["block"]
        blocks["G"] = PICKS["rule_names"]["picks"][q]["block"]
    if "E" in arms:
        blocks["E"] = graphify_block(q, st)
    st["evidence"] = {a: {"tokens": est_tokens(blocks[a] + ev.text), "has_answer": hit(blocks[a] + ev.text, item["accept"]),
                          "map_has_answer": hit(blocks[a], item["accept"])} for a in blocks}
    st["blocks"] = blocks; st["intent"] = ev.intent; st["today_evidence"] = ev.text
    if "D" in arms and "graphify_query" not in st:
        p = subprocess.run([GRAPHIFY, "query", q, "--budget", "1500"], cwd=repo, capture_output=True, text=True, timeout=600)
        st["graphify_query"] = p.stdout
    if "D" in arms:
        st["evidence"]["D"] = {"tokens": est_tokens(st["graphify_query"]), "has_answer": hit(st["graphify_query"], item["accept"])}
    save()
print("evidence contains the answer:", {a: sum(st["evidence"].get(a, {}).get("has_answer", False) for st in state["questions"].values())
                                        for a in "ABCDEFG"}, "of", len(questions), flush=True)
print("the map block itself names the right place:", {a: sum(st["evidence"].get(a, {}).get("map_has_answer", False) for st in state["questions"].values())
                                                    for a in "BCEFG"}, flush=True)
if os.environ.get("EVIDENCE_ONLY"):
    sys.exit(0)

# phase 2: answers
for arm in arms:
    for item in questions:
        q = item["q"]; st = state["questions"][q]
        ans = st.setdefault("answers", {})
        if arm in ans:
            continue
        ev = copy.copy(evs[q])
        if arm == "D":
            ev.text = st["graphify_query"] or "(graphify returned nothing)"; ev.intent = "find"; ev.usage_sites = []; ev.assumed = []
        else:
            ev.text = st["blocks"].get(arm, "") + ev.text
        ev.tokens = est_tokens(ev.text)
        t = time.time()
        try:
            res = chat.respond(eng, q, ev, llm)
            text = res["answer"]; usage = res["usage"]
        except Exception as e:
            text = f"ERROR {e!r}"; usage = {}
        ans[arm] = {"answer": text, "right": hit(text, item["accept"]), "seconds": round(time.time() - t, 1),
                    "prompt_tokens": usage.get("prompt_tokens"), "words": len(text.split())}
        save()
        print(f"[{arm}] {'RIGHT' if ans[arm]['right'] else 'wrong'} {ans[arm]['seconds']:.0f}s | {q[:60]} | {text[:150]!r}", flush=True)
    print(f"== arm {arm}: {sum(st['answers'][arm]['right'] for st in state['questions'].values() if arm in st.get('answers', {}))} of {len(questions)} right", flush=True)
