"""The "where is X handled" questions through the chat as it ships (`chat.answer`), with the area
step on or off.
usage: chat_check.py <repo> <questions.json> <out.json> [on|off]
The model is taken from INTELLIGRAPH_LLM_URL / INTELLIGRAPH_LLM_MODEL, as the chat does."""
import json
import re, os, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
repo, q_path, out = sys.argv[1:4]
mode = sys.argv[4] if len(sys.argv) > 4 else "on"
os.environ["INTELLIGRAPH_CHAT_AREAS"] = "1" if mode == "on" else "0"
from intelligraph import chat                       # noqa: E402
from intelligraph.workspace import Workspace        # noqa: E402

ws = Workspace(repo, use_config=False)
ws.build()
llm = chat.LLM.from_env()
questions = json.load(open(q_path))
state = json.load(open(out)) if os.path.exists(out) else {}
rows = state.setdefault(mode, {})


class Counting:
    """Counts what each question costs: calls, tokens in, tokens out."""
    def __init__(self, inner):
        self.inner, self.calls, self.prompt, self.completion = inner, 0, 0, 0

    def chat(self, *a, **kw):
        res = self.inner.chat(*a, **kw)
        self.calls += 1
        self.prompt += (res.get("usage") or {}).get("prompt_tokens") or 0
        self.completion += (res.get("usage") or {}).get("completion_tokens") or 0
        return res

    def __getattr__(self, name):
        return getattr(self.inner, name)


def hit(text, accept):
    return any(a.lower() in text.lower() for a in accept)


for item in questions:
    q = item["q"]
    if q in rows:
        continue
    counted = Counting(llm)
    t = time.time()
    res = chat.answer(ws.engine, q, counted)
    # what the model wrote, without the line the chat adds itself when the answer leaves the picked folders out
    own = re.split(r"\n\nWhere to look, picked from the map[^\n]*\Z", res["answer"])[0]
    rows[q] = {"accept": item["accept"], "answer": res["answer"], "right_automatic": hit(res["answer"], item["accept"]),
               "in_the_models_own_words": hit(own, item["accept"]), "areas": res.get("areas", []),
               "evidence_has_it": hit(res["evidence"], item["accept"]), "areas_picked": chat.MAP_HEAD in res["evidence"],
               "evidence_tokens": res["evidence_tokens"], "calls": counted.calls, "prompt_tokens": counted.prompt,
               "completion_tokens": counted.completion, "seconds": round(time.time() - t, 1)}
    json.dump(state, open(out, "w"), indent=1)
    r = rows[q]
    print(f"[{mode}] {'RIGHT' if r['right_automatic'] else 'wrong'} own={'Y' if r['in_the_models_own_words'] else '-'} ev={'Y' if r['evidence_has_it'] else '-'} "
          f"map={'Y' if r['areas_picked'] else '-'} {r['calls']} calls {r['prompt_tokens']}t {r['seconds']:.0f}s | {q[:60]}", flush=True)
done = list(rows.values())
print(f"== {mode}: right {sum(r['right_automatic'] for r in done)} of {len(done)}; in the model's own words "
      f"{sum(r['in_the_models_own_words'] for r in done)}; evidence has it "
      f"{sum(r['evidence_has_it'] for r in done)}; areas picked {sum(r['areas_picked'] for r in done)}; "
      f"avg calls {sum(r['calls'] for r in done) / len(done):.1f}, avg prompt tokens {sum(r['prompt_tokens'] for r in done) // len(done)}", flush=True)
