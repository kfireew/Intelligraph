"""The map as a menu: the model is shown the list of areas once and names the ones a question is about.
usage: pick_areas.py <areas-named.json> <questions.json> <out.json>"""
import json, os, re, sys, time, urllib.request
areas_path, q_path, out = sys.argv[1:4]
areas = json.load(open(areas_path))["areas"]
questions = json.load(open(q_path))
URL = os.environ.get("LLM_URL", "http://127.0.0.1:8081/v1/chat/completions")

def ask(prompt, max_tokens=24):
    body = json.dumps({"model": "qwen", "messages": [{"role": "user", "content": prompt}], "max_tokens": max_tokens,
                       "temperature": 0.0, "cache_prompt": True, "chat_template_kwargs": {"enable_thinking": False}}).encode()
    with urllib.request.urlopen(urllib.request.Request(URL, body, {"Content-Type": "application/json"}), timeout=900) as r:
        j = json.load(r)
    return j["choices"][0]["message"]["content"].strip(), j.get("usage", {})

def menu(named):
    lines = []
    for k, a in enumerate(areas, 1):
        if named:
            lines.append(f"{k}. {a['model_name']}: {a['model_does']}")
        else:
            lines.append(f"{k}. {a['rule_name']} - " + ", ".join(u.rstrip('/*') for u, _n in a["dirs"][:3]))
    return "\n".join(lines)

def block(picked, named):
    if not picked:
        return ""
    ls = []
    for a in picked:
        folders = ", ".join(u.rstrip("/*") for u, _n in a["dirs"][:5])
        keys = ", ".join(s["name"] for s in a["symbols"][:5])
        head = f"{a['model_name']}: {a['model_does']}" if named else a["rule_name"]
        ls.append(f"- {head} Folders: {folders}. Key names: {keys}.")
    return "MAP - parts of this repository that may be meant by the question:\n" + "\n".join(ls) + "\n\n"

res = json.load(open(out)) if os.path.exists(out) else {}
for variant, named in (("model_names", True), ("rule_names", False)):
    m = menu(named)
    store = res.setdefault(variant, {"menu_chars": len(m), "picks": {}})
    for item in questions:
        q = item["q"]
        if q in store["picks"]:
            continue
        prompt = ("These are the parts of a code repository:\n" + m + "\n\nA developer asks: \"" + q + "\"\n"
                  "Which parts most likely hold what is asked about? Answer with at most 3 numbers from the list, "
                  "most likely first, separated by commas. Numbers only.")
        t = time.time()
        text, usage = ask(prompt)
        nums = [int(x) for x in re.findall(r"\d+", text) if 1 <= int(x) <= len(areas)][:3]
        picked = [areas[n - 1] for n in dict.fromkeys(nums)]
        b = block(picked, named)
        ok = any(x.lower() in b.lower() for x in item["accept"])
        store["picks"][q] = {"raw": text, "picked": nums, "block": b, "map_has_answer": ok,
                             "seconds": round(time.time() - t, 1), "prompt_tokens": usage.get("prompt_tokens")}
        json.dump(res, open(out, "w"), indent=1)
        print(f"[{variant}] {'Y' if ok else '-'} {time.time()-t:4.0f}s {usage.get('prompt_tokens')}t {nums} | {q[:64]}", flush=True)
    print(f"== {variant}: the picked parts name the right place for {sum(p['map_has_answer'] for p in store['picks'].values())} of {len(questions)}", flush=True)
