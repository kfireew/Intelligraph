"""Give each area a name and one sentence with one short call to the model (the name by rule is already there).
usage: name_areas.py <areas.json> <out.json>"""
import json, os, re, sys, time, urllib.request
src, out = sys.argv[1:3]
d = json.load(open(src))
URL = os.environ.get("LLM_URL", "http://127.0.0.1:8081/v1/chat/completions")

def ask(prompt, max_tokens=90):
    body = json.dumps({"model": "qwen", "messages": [{"role": "user", "content": prompt}], "max_tokens": max_tokens,
                       "temperature": 0.1, "chat_template_kwargs": {"enable_thinking": False}}).encode()
    req = urllib.request.Request(URL, body, {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=600) as r:
        j = json.load(r)
    return j["choices"][0]["message"]["content"].strip(), j.get("usage", {})

t0 = time.time(); tin = tout = 0
for k, a in enumerate(d["areas"]):
    lines = ["Folders: " + ", ".join(u for u, _n in a["dirs"][:6])]
    for s in a["symbols"][:8]:
        lines.append(f"- {s['name']} ({s['kind']})" + (f": {s['doc'][:110]}" if s["doc"] else ""))
    prompt = ("These folders and names belong to one part of a software project.\n" + "\n".join(lines) +
              "\n\nAnswer with exactly two lines:\nNAME: a 2-5 word plain-language name for this part\n"
              "DOES: one sentence, in everyday words, saying what this part of the product does for its users")
    try:
        text, usage = ask(prompt)
    except Exception as e:
        text, usage = "", {}
        print("failed:", e, flush=True)
    tin += usage.get("prompt_tokens", 0); tout += usage.get("completion_tokens", 0)
    m1 = re.search(r"NAME:\s*(.+)", text); m2 = re.search(r"DOES:\s*(.+)", text)
    a["model_name"] = m1.group(1).strip().strip('"*') if m1 else ""
    a["model_does"] = m2.group(1).strip() if m2 else ""
    json.dump(d, open(out, "w"), indent=1)
    if k < 5 or k % 10 == 0:
        print(f"[{k}] {a['rule_name']}  =>  {a['model_name']} | {a['model_does'][:110]}", flush=True)
d["naming"] = {"calls": len(d["areas"]), "seconds": round(time.time() - t0), "prompt_tokens": tin, "completion_tokens": tout}
json.dump(d, open(out, "w"), indent=1)
print(d["naming"])
