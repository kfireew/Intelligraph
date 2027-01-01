#!/usr/bin/env python3
"""Ask the chat a set of questions with known answers and score what comes back.

    python bench/chat_eval.py --repo /path/to/checkout --questions bench/questions/excalidraw.json \\
        --url http://your-llm-host/v1 --model your-model-name --context 8192

For each question it reports whether the answer contains the expected facts, how long the
answer is, how much evidence the model was shown and how long it took. Point it at the model
you actually use: results from a stronger model say little about a small one.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from intelligraph import chat                    # noqa: E402
from intelligraph.workspace import Workspace     # noqa: E402


def check(q: dict, answer: str, focus=()) -> dict:
    low = answer.lower()
    missing = []
    if q.get("focus_has") and not any(q["focus_has"].lower() == f.split(".")[-1].lower() for f in focus):
        missing.append(f"evidence about {q['focus_has']}")
    if q.get("max_words") and len(answer.split()) > q["max_words"]:
        missing.append(f"at most {q['max_words']} words")
    for group in q.get("must_contain", []):
        alts = group if isinstance(group, list) else [group]
        if not any(a.lower() in low for a in alts):
            missing.append(alts[0])
    wrong = [b for b in q.get("must_not_contain", []) if b.lower() in low]
    for pat in q.get("must_match", []):
        if not re.search(pat, answer, re.I | re.S):
            missing.append(f"/{pat}/")
    return {"correct": bool(answer) and not missing and not wrong, "missing": missing, "wrong": wrong}


def pasted_log(lines: int) -> str:
    """A console dump of the kind people paste in front of a question: an error, frames inside
    libraries, and build chatter. None of it names the project's own code."""
    if not lines:
        return ""
    frames = ["commitHookEffectListMount", "invokeGuardedCallbackDev", "flushPassiveEffects", "performSyncWorkOnRoot",
              "workLoopSync", "renderWithHooks", "beginWork", "callCallback", "dispatchEvent", "batchedUpdates"]
    out = ["Uncaught TypeError: Cannot read properties of undefined (reading 'width')"]
    for i in range(lines):
        if i % 7 == 6:
            out.append(f"[vite] hmr update /src/chunk-{i}.tsx (x{i % 5 + 1}) {1700000000 + i * 13}")
        else:
            out.append(f"    at {frames[i % len(frames)]} (node_modules/react-dom/cjs/react-dom.development.js:{20000 + i * 37}:{i % 80})")
    return "\n".join(out) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--repo", required=True)
    ap.add_argument("--questions", required=True)
    ap.add_argument("--url", required=True)
    ap.add_argument("--model", required=True)
    ap.add_argument("--api-key", default=os.environ.get("INTELLIGRAPH_LLM_TOKEN", ""))
    ap.add_argument("--context", type=int, default=8192, help="the model's context window in tokens")
    ap.add_argument("--max-tokens", type=int, default=1024)
    ap.add_argument("--timeout", type=int, default=1800)
    ap.add_argument("--only", default="")
    ap.add_argument("--out", default="", help="write one JSON line per question here")
    args = ap.parse_args(argv)

    ws = Workspace(os.path.abspath(args.repo))
    ws.build()
    llm = chat.LLM(args.url, args.model, key=args.api_key, timeout=args.timeout)
    with open(args.questions, encoding="utf-8") as f:
        questions = json.load(f)["questions"]
    if args.only:
        questions = [q for q in questions if q["id"] in set(args.only.split(","))]
    rows = []
    for q in questions:
        t0 = time.time()
        try:
            asked = pasted_log(q.get("paste_lines", 0)) + q["question"]
            res = chat.answer(ws.engine, asked, llm, history=q.get("history"),
                              max_tokens=args.max_tokens, context=args.context)
            answer, err = res["answer"], ""
        except chat.LLMError as e:
            res, answer, err = {}, "", f"{e} {e.detail[:200]}"
        row = {"id": q["id"], "question": q["question"], **check(q, answer, res.get("focus") or []),
               "focus": (res.get("focus") or [])[:4], "assumed": res.get("assumed") or [],
               "model_read_it": bool(res.get("planned_terms")),
               "answer_words": len(answer.split()), "evidence_tokens": res.get("evidence_tokens", 0),
               "prompt_tokens": (res.get("usage") or {}).get("prompt_tokens"),
               "completion_tokens": (res.get("usage") or {}).get("completion_tokens"),
               "intent": res.get("intent", ""), "notes": res.get("notes", []), "error": err,
               "seconds": round(time.time() - t0, 1), "answer": answer}
        rows.append(row)
        if args.out:
            with open(args.out, "a", encoding="utf-8") as f:
                f.write(json.dumps(row) + "\n")
        print(f"{q['id']:<22} {'RIGHT' if row['correct'] else 'WRONG':<6} {row['answer_words']:>4} words  "
              f"evidence {row['evidence_tokens']:>5} tok  prompt {row['prompt_tokens']}  {row['seconds']:>6}s"
              + ("  [model read the question]" if row["model_read_it"] else "")
              + (f"  missing: {row['missing']}" if row["missing"] else "")
              + (f"  must not say: {row['wrong']}" if row["wrong"] else "")
              + (f"  error: {err}" if err else ""), flush=True)
    n = len(rows)
    if n:
        words = sorted(r["answer_words"] for r in rows)
        peak = max((r["prompt_tokens"] or 0) + (r["completion_tokens"] or 0) for r in rows)
        print(f"\nmodel {args.model}, context {args.context}: {sum(r['correct'] for r in rows)}/{n} right, "
              f"median answer {words[n // 2]} words (longest {words[-1]}), "
              f"largest request {peak} tokens, {round(sum(r['seconds'] for r in rows) / n)}s per question")
    return 0


if __name__ == "__main__":
    sys.exit(main())
