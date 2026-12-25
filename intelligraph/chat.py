"""Question answering over the index.

The old chat stuffed a large, loosely relevant context into the prompt and told
the model to "be thorough". Small models then echoed the context back. This
module does the sifting *before* the model sees anything:

1. `build_evidence` picks the few symbols/files the question is about and
   builds a small evidence pack (default budget 2,200 tokens) with exact
   locations. It is deterministic and needs no model.
2. `answer` sends that pack with a short, strict prompt: answer first, cite
   path:line, say what is missing instead of guessing.

Works with any OpenAI-compatible chat endpoint (vLLM, Ollama, LM Studio, ...).
"""

from __future__ import annotations

import json
import os
import re
import ssl
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field

from .textutil import STOPWORDS, est_tokens

SYSTEM_PROMPT = """You answer questions about a codebase. Use only the EVIDENCE in the user message.

Rules:
1. Start with the direct answer in one to three sentences. No preamble, do not repeat the question.
2. Then add only what the question needs: a short list or a few sentences. Stop when the question is answered.
3. Refer to code as path:line exactly as written in the evidence. Never invent a path, name or line number.
4. If the evidence does not answer the question, say so in one sentence, name the closest thing that was found, and stop. Do not guess.
5. Quote code only when it is the answer, at most 15 lines.
6. No headings, no closing summary, no advice that was not asked for."""

PLAN_PROMPT = """You help search a codebase. Given a question, list up to 3 search terms that would find the relevant code: exact identifiers if the question names them, otherwise short phrases of 1-3 words. One per line, nothing else."""

_USAGE_RE = re.compile(
    r"\b(who|what|where)\b.{0,30}\b(uses?|calls?|references?|imports?|depends?)\b|\bused\b|\busages?\b|\bcallers?\b"
    r"|\bimpact\b|\bbreaks?\b|\baffected\b|\bsafe to (change|remove|delete|rename)\b|\bdependents?\b|\breferences to\b", re.I)
_OVERVIEW_RE = re.compile(
    r"\b(overview|architecture|structure|organi[sz]ed|layout|high.level|big picture|main (parts|modules|components))\b"
    r"|\bwhat (does|is) (this|the) (project|repo|repository|codebase|app|application)\b", re.I)
_TRACE_RE = re.compile(r"\bhow does\b.{1,60}\b(reach|get to|end up|call|lead to|connect)\b|\bpath (from|between)\b|\bflow from\b", re.I)
_IDENT_RE = re.compile(r"`([^`\n]{1,80})`|\b([A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)+)\b|\b([A-Za-z_$][\w$]*)\b")
_PATH_RE = re.compile(r"[\w@./\\-]+\.(?:tsx?|jsx?|mjs|cjs|py|md|json|go|java|rs|cs)\b(?::\d+(?:-\d+)?)?")


@dataclass
class Evidence:
    text: str
    tokens: int
    intent: str
    focus: list = field(default_factory=list)       # symbol names the pack is about
    sources: list = field(default_factory=list)     # path[:line] strings present in the pack
    confident: bool = True


def _looks_like_identifier(tok: str) -> bool:
    if len(tok) < 3:
        return False
    if "_" in tok or "." in tok or "$" in tok:
        return True
    return bool(re.search(r"[a-z][A-Z]|[A-Z]{2,}[a-z]|^[A-Z][a-z]+[A-Z]", tok)) or (tok.isupper() and len(tok) >= 3)


def candidate_names(question: str) -> list[str]:
    """Identifiers the question explicitly names, most explicit first."""
    out, seen = [], set()

    def add(tok):
        tok = tok.strip().strip("()")
        if tok and tok.lower() not in seen:
            seen.add(tok.lower())
            out.append(tok)

    for m in _IDENT_RE.finditer(question):
        if m.group(1):
            add(m.group(1))
    for m in _IDENT_RE.finditer(question):
        if m.group(2):
            add(m.group(2))
        elif m.group(3) and _looks_like_identifier(m.group(3)):
            add(m.group(3))
    return out


def build_evidence(engine, question: str, history: list | None = None, budget_tokens: int = 2200,
                   repo: str | None = None, extra_terms: list | None = None) -> Evidence:
    q = (question or "").strip()
    if not q:
        return Evidence("(empty question)", 0, "none", confident=False)
    intent = "explain"
    if _OVERVIEW_RE.search(q):
        intent = "overview"
    elif _TRACE_RE.search(q):
        intent = "trace"
    elif _USAGE_RE.search(q):
        intent = "usages"

    # 1. symbols the question names outright
    hits, seen = [], set()

    def take(hit, why):
        key = (id(hit.idx), hit.row["id"])
        if key not in seen:
            seen.add(key)
            hits.append((hit, why))

    names = candidate_names(q)
    for name in names[:6]:
        hit, _ = engine._resolve_symbol(name, repo)
        if hit and (hit.row["name"].lower() == name.split(".")[-1].lower()):
            take(hit, "named")
    # ... and plain words that are exactly the name of an exported symbol
    # ("how does the persist middleware work" -> the function `persist`)
    plain = 0
    for word in re.findall(r"[A-Za-z_][\w]*", q):
        if plain >= 2 or len(word) < 4 or word.lower() in STOPWORDS or word in names:
            continue
        hit, _ = engine._resolve_symbol(word, repo)
        if (hit and hit.row["name"].lower() == word.lower() and not hit.row["parent"] and hit.row["exported"]
                and hit.row["kind"] in ("function", "class", "const", "interface", "type", "enum")):
            take(hit, "named")
            plain += 1
    paths = [m.group(0) for m in _PATH_RE.finditer(q)]
    # 2. follow-ups ("where is it used?") inherit the previous question's subject
    if not hits and not paths and history:
        for prev in reversed([h for h in history if h.get("role") == "user"][-3:]):
            for name in candidate_names(str(prev.get("content") or ""))[:4]:
                hit, _ = engine._resolve_symbol(name, repo)
                if hit:
                    take(hit, "previous question")
            if hits:
                break
    # 3. otherwise search by the question's words
    confident = bool(hits or paths) or intent == "overview"
    searched = ""
    if len(hits) < 3 and intent != "overview":
        words = [w for w in re.findall(r"[A-Za-z_][\w]*", q) if w.lower() not in STOPWORDS and len(w) > 2]
        queries = [" ".join(words[:8])] if words else []
        queries += [t for t in (extra_terms or []) if t]
        for query in queries[:4]:
            found = engine._search(query, repo=repo, limit=6)
            if not found:
                continue
            searched = searched or query
            top = found[0].score
            for h in found[:4]:
                if h.score >= top * 0.6 and h.row["kind"] not in ("prop", "member"):
                    take(h, "search")
                if len(hits) >= 4:
                    break
        if hits and not confident:
            confident = hits[0][0].score >= 45

    parts: list[str] = []
    sources: list[str] = []
    focus = [h.row["qname"] for h, _ in hits]
    remaining = budget_tokens

    def push(block: str, limit: int | None = None) -> bool:
        nonlocal remaining
        from .server import cap
        block = cap(block, min(limit or remaining, remaining))
        cost = est_tokens(block) + 2
        if cost > remaining + 40 or remaining < 60:
            return False
        parts.append(block)
        remaining -= cost
        sources.extend(re.findall(r"[\w@./-]+\.\w+:\d+", block))
        return True

    if intent == "overview" or (not hits and not paths):
        push(engine.map("", repo=repo), 900)
        if not hits and not paths and intent != "overview":
            confident = False
    for p in paths[:2]:
        push(engine.show(p, repo=repo, max_lines=60), 700)
    if searched and not any(why == "named" for _, why in hits):
        # the question named nothing: give the model the candidate list, not just the top guess
        push(engine.find(searched, repo=repo, limit=6), 380)
    if intent == "trace" and len(hits) >= 2:
        push(engine.trace(hits[0][0].row["qname"], hits[1][0].row["qname"], repo=repo), 400)
    for i, (hit, why) in enumerate(hits[:4]):
        qn = hit.row["qname"]
        if intent == "usages" and i == 0:
            push(engine.usages(qn, repo=repo), 900)
            push(engine._show_symbol(hit, [], 25), 450)
            continue
        lines = 60 if i == 0 else (30 if i == 1 else 14)
        if not push(engine._show_symbol(hit, [], lines), 1000 if i == 0 else 500):
            break
        if i == 0 and hit.row["end"] - hit.row["line"] <= 2 and hit.row["kind"] in ("const", "function", "var"):
            # a thin wrapper (`export const persist = persistImpl as ...`): the substance is what it wraps
            try:
                callees = engine._callee_rows(hit.idx, hit.row["file_id"], qn, hit.row["kind"])
            except Exception:
                callees = []
            for c in callees[:1]:
                if c["to_file"] == hit.row["file_id"]:
                    inner, _ = engine._resolve_symbol(f"{c['path']}#{c['to_name']}", repo)
                    if inner and (id(inner.idx), inner.row["id"]) not in seen:
                        seen.add((id(inner.idx), inner.row["id"]))
                        focus.append(inner.row["qname"])
                        push(engine._show_symbol(inner, [], 60), 900)
    if intent == "explain" and hits and remaining > 350:
        first = hits[0][0]
        if first.row["nfiles"] and first.row["kind"] != "section":
            push(engine.usages(first.row["qname"], repo=repo, limit=5), 320)
    text = "\n\n".join(parts) if parts else "(nothing relevant was found in the index)"
    return Evidence(text=text, tokens=est_tokens(text), intent=intent, focus=focus,
                    sources=sorted(set(sources)), confident=confident and bool(parts))


def build_messages(question: str, evidence: Evidence, history: list | None = None) -> list[dict]:
    msgs = [{"role": "system", "content": SYSTEM_PROMPT}]
    for h in (history or [])[-4:]:
        role = h.get("role")
        content = str(h.get("content") or "")
        if role in ("user", "assistant") and content:
            msgs.append({"role": role, "content": content[:1200]})
    msgs.append({"role": "user", "content": f"QUESTION: {question.strip()}\n\nEVIDENCE:\n{evidence.text}"})
    return msgs


def check_citations(answer_text: str, evidence: Evidence) -> list[str]:
    """Paths the answer cites that do not appear in the evidence."""
    known = {s.split(":")[0] for s in evidence.sources}
    known |= set(re.findall(r"[\w@./-]+\.[A-Za-z]{1,5}\b", evidence.text))
    bad = []
    for m in re.finditer(r"[\w@./-]+/[\w@.-]+\.[A-Za-z]{1,5}\b", answer_text):
        p = m.group(0)
        if p not in known and not any(k.endswith(p) or p.endswith(k) for k in known) and p not in bad:
            bad.append(p)
    return bad


class LLM:
    """Minimal OpenAI-compatible chat client (standard library only)."""

    def __init__(self, url: str, model: str, key: str = "", timeout: float = 180.0, verify_tls: bool = True):
        url = url.rstrip("/")
        if not url.endswith("/chat/completions"):
            url += "/chat/completions" if url.endswith("/v1") else "/v1/chat/completions"
        self.url, self.model, self.key, self.timeout = url, model, key, timeout
        # extra request fields, e.g. {"chat_template_kwargs": {"enable_thinking": false}}
        try:
            self.extra = json.loads(os.environ.get("INTELLIGRAPH_LLM_EXTRA_BODY") or "{}")
        except ValueError:
            self.extra = {}
        self._ctx = None
        if not verify_tls:
            self._ctx = ssl.create_default_context()
            self._ctx.check_hostname = False
            self._ctx.verify_mode = ssl.CERT_NONE

    @classmethod
    def from_env(cls, url: str | None = None, model: str | None = None):
        url = url or os.environ.get("INTELLIGRAPH_LLM_URL", "")
        model = model or os.environ.get("INTELLIGRAPH_LLM_MODEL", "")
        if not url or not model:
            return None
        return cls(url, model, key=os.environ.get("INTELLIGRAPH_LLM_TOKEN") or os.environ.get("INTELLIGRAPH_LLM_KEY", ""),
                   verify_tls=os.environ.get("INTELLIGRAPH_LLM_INSECURE", "") not in ("1", "true"))

    def _request(self, payload: dict):
        headers = {"Content-Type": "application/json"}
        if self.key:
            headers["Authorization"] = f"Bearer {self.key}"
        req = urllib.request.Request(self.url, data=json.dumps(payload).encode("utf-8"), headers=headers)
        return urllib.request.urlopen(req, timeout=self.timeout, context=self._ctx)

    def complete(self, messages: list, max_tokens: int = 700, temperature: float = 0.1) -> str:
        payload = {**self.extra, "model": self.model, "messages": messages, "max_tokens": max_tokens,
                   "temperature": temperature, "stream": False}
        with self._request(payload) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
        try:
            return (data["choices"][0]["message"].get("content") or "").strip()
        except (KeyError, IndexError, TypeError):
            raise RuntimeError(f"unexpected reply from the model endpoint: {str(data)[:200]}")

    def stream(self, messages: list, max_tokens: int = 700, temperature: float = 0.1):
        payload = {**self.extra, "model": self.model, "messages": messages, "max_tokens": max_tokens,
                   "temperature": temperature, "stream": True}
        with self._request(payload) as resp:
            for raw in resp:
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                body = line[5:].strip()
                if body == "[DONE]":
                    break
                try:
                    delta = json.loads(body)["choices"][0].get("delta", {}).get("content")
                except (ValueError, KeyError, IndexError):
                    continue
                if delta:
                    yield delta


def strip_reasoning(text: str) -> str:
    """Drop <think>…</think> blocks some models emit before the answer."""
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)
    return re.sub(r"^.*?</think>", "", text, flags=re.S).strip()


def answer(engine, question: str, llm: LLM, history: list | None = None, repo: str | None = None,
           budget_tokens: int = 2200, max_tokens: int = 2048) -> dict:
    t0 = time.time()
    ev = build_evidence(engine, question, history, budget_tokens, repo)
    planned = []
    if not ev.confident:
        # one cheap extra call: let the model turn a vague question into search terms
        try:
            raw = llm.complete([{"role": "system", "content": PLAN_PROMPT},
                                {"role": "user", "content": question}], max_tokens=400)
            planned = [re.sub(r"^[-*\d.\s]+", "", l).strip("`\"' ") for l in strip_reasoning(raw).split("\n")]
            planned = [p for p in planned if 2 < len(p) < 60][:3]
            if planned:
                ev2 = build_evidence(engine, question, history, budget_tokens, repo, extra_terms=planned)
                if ev2.focus:
                    ev = ev2
        except (urllib.error.URLError, RuntimeError, OSError, ValueError):
            planned = []
    text = strip_reasoning(llm.complete(build_messages(question, ev, history), max_tokens=max_tokens))
    bad = check_citations(text, ev)
    if bad:
        text += "\n\n(not verified against the index: " + ", ".join(bad[:4]) + ")"
    return {"answer": text, "evidence": ev.text, "evidence_tokens": ev.tokens, "intent": ev.intent,
            "focus": ev.focus, "sources": ev.sources, "planned_terms": planned,
            "seconds": time.time() - t0}
