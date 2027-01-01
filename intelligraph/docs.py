"""Documentation generated from the index.

`harvest_summaries` runs with every build: it collects the one-line purpose of
each package/directory from what the repository already says about itself
(package.json descriptions, README openings, Python module docstrings) and
stores them as notes, which `map` then shows.

`generate` writes a small Markdown site: an overview, one page per module
(directory) with its public API, dependencies and dependents, and a glossary
of the most-used symbols. The structure is derived from the index, so every
location is checkable.

With `llm` given it becomes the auto-documenter: for each module the model is
shown a compact fact sheet (a fraction of its context window) and writes the
purpose, a few "how it works" points and one line for each exported symbol
that has no doc comment. What it writes is checked before it is kept: a
statement naming code that is not in the fact sheet is dropped. Results are
cached in the output directory next to the pages, keyed by a hash of the fact
sheet, so the next run calls the model only for modules whose code changed.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections import Counter, defaultdict

from .index import ROLE_SOURCE, Index
from .textutil import clip, est_tokens

_SKIP_PARA = re.compile(r"^\s*($|#|!\[|<|\[!\[|---|===|```|\||>|\[\!)")


def _first_paragraph(text: str, limit: int = 240) -> str:
    out = []
    for ln in text.split("\n"):
        if _SKIP_PARA.match(ln):
            if out:
                break
            continue
        out.append(ln.strip())
        if sum(len(x) for x in out) > limit:
            break
    para = re.sub(r"<[^>]+>", "", " ".join(out))
    para = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", para)
    para = re.sub(r"[`*_]", "", para).strip()
    return clip(para, limit)


def harvest_summaries(idx: Index) -> int:
    """Collect directory/package purposes into notes(kind='summary')."""
    c = idx.conn()
    found: dict[str, str] = {}
    paths = [r["path"] for r in c.execute("SELECT path FROM files")]
    dirs = {os.path.dirname(p) for p in paths}
    # README openings
    for p in paths:
        base = os.path.basename(p).lower()
        if base in ("readme.md", "readme.mdx"):
            try:
                para = _first_paragraph(idx.text(p))
            except OSError:
                continue
            if len(para) > 25:
                found[os.path.dirname(p)] = para
    # package.json descriptions (more specific than a README intro)
    for r in c.execute("SELECT dir FROM packages").fetchall():
        try:
            with open(os.path.join(idx.root, r["dir"], "package.json"), encoding="utf-8-sig") as f:
                desc = (json.load(f) or {}).get("description")
        except (OSError, ValueError):
            continue
        if isinstance(desc, str) and len(desc.strip()) > 10:
            found.setdefault(r["dir"], clip(desc.strip(), 240))
    # python package docstrings
    for d in dirs:
        init = f"{d}/__init__.py" if d else "__init__.py"
        if init in paths and d not in found:
            try:
                head = idx.text(init)[:1500]
            except OSError:
                continue
            m = re.match(r'\s*(?:#[^\n]*\n)*\s*[ru]?("""|\'\'\')(.+?)\1', head, re.S)
            if m:
                para = _first_paragraph(m.group(2))
                if len(para) > 15:
                    found[d] = para
    with idx._write_lock:
        c.execute("DELETE FROM notes WHERE kind='summary' AND layer='harvest'")
        c.executemany("INSERT INTO notes VALUES(?, 'summary', ?, 'harvest')", list(found.items()))
        c.commit()
    return len(found)


# ── Markdown site ─────────────────────────────────────────────────
CACHE_FILE = ".intelligraph-docs.json"
CACHE_VERSION = 1


class DocsResult(list):
    """The written file paths, plus `report`: what the model was asked and what was kept."""

    def __init__(self, paths=(), report=None):
        super().__init__(paths)
        self.report = report or {}


def _modules(idx: Index, max_modules: int = 80) -> list[str]:
    """Directories worth a page: they directly contain source files."""
    c = idx.conn()
    counts: Counter = Counter()
    for r in c.execute("SELECT path FROM files WHERE role=? AND lang NOT IN ('md', 'html')", (ROLE_SOURCE,)):
        counts[os.path.dirname(r["path"])] += 1
    mods = [d for d, n in counts.items() if n >= 1]
    mods.sort(key=lambda d: (-counts[d], d))
    return sorted(mods[:max_modules])


def _slug(d: str) -> str:
    return (d or "root").replace("/", "__").replace(".", "_")


class _Module:
    """Everything the index knows about one directory, read once."""

    def __init__(self, idx: Index, d: str):
        c = idx.conn()
        self.idx, self.dir = idx, d
        like = (d + "/%") if d else "%"
        self.files = [r for r in c.execute(
            "SELECT * FROM files WHERE path LIKE ? AND role=? AND lang NOT IN ('md', 'html') ORDER BY path", (like, ROLE_SOURCE))
            if os.path.dirname(r["path"]) == d]
        fids = [f["id"] for f in self.files]
        marks = ",".join("?" * len(fids)) or "NULL"
        self.tops = {f["id"]: [r["name"] for r in c.execute(
            "SELECT name FROM symbols WHERE file_id=? AND parent='' GROUP BY name"
            " ORDER BY exported DESC, MAX(nfiles) DESC, MIN(line) LIMIT 6", (f["id"],))] for f in self.files}
        self.api = c.execute(
            f"SELECT s.*, f.path FROM symbols s JOIN files f ON f.id=s.file_id WHERE s.file_id IN ({marks})"
            " AND s.parent='' AND s.exported=1 ORDER BY s.nfiles DESC, f.path, s.line LIMIT 60", fids).fetchall()
        if not self.api:        # languages without an export keyword: the top-level definitions
            self.api = c.execute(
                f"SELECT s.*, f.path FROM symbols s JOIN files f ON f.id=s.file_id WHERE s.file_id IN ({marks})"
                " AND s.parent='' AND s.kind IN ('function','class') AND s.name NOT LIKE '\\_%' ESCAPE '\\'"
                " ORDER BY s.nfiles DESC, f.path, s.line LIMIT 40", fids).fetchall()
        self.deps: Counter = Counter()
        self.dep_names: dict[str, list] = defaultdict(list)
        for r in c.execute(f"SELECT f.path, i.names FROM imports i JOIN files f ON f.id=i.target"
                           f" WHERE i.file_id IN ({marks})", fids):
            dd = os.path.dirname(r["path"])
            if dd != d:
                self.deps[dd] += 1
                for n in re.findall(r"[A-Za-z_$][\w$]*", r["names"] or "")[:6]:
                    if n not in self.dep_names[dd] and n not in ("as", "default", "type"):
                        self.dep_names[dd].append(n)
        self.ext: Counter = Counter()
        for r in c.execute(f"SELECT spec FROM imports WHERE target IS NULL AND file_id IN ({marks})", fids):
            if not r["spec"].startswith("."):
                self.ext[r["spec"]] += 1
        self.users: Counter = Counter()
        for r in c.execute(f"SELECT f.path FROM imports i JOIN files f ON f.id=i.file_id"
                           f" WHERE i.target IN ({marks})", fids):
            dd = os.path.dirname(r["path"])
            if dd != d:
                self.users[dd] += 1

    def excerpt(self, sym, lines: int = 12, follow: bool = True) -> str:
        try:
            text = self.idx.text(sym["path"]).split("\n")
        except OSError:
            return ""
        a = sym["line"] - 1
        b = min(len(text), max(a + 1, min(sym["end"] or a + 1, a + lines)))
        body = "\n".join(ln.rstrip()[:150] for ln in text[a:b])
        if (sym["end"] or 0) > b:
            body += "\n  …"
        if b - a <= 2 and follow:
            # `export const persist = persistImpl as Persist`: the substance is in what it points at
            for name in _WORD.findall(body.split("=", 1)[-1]):
                if name == sym["name"]:
                    continue
                inner = self.idx.conn().execute(
                    "SELECT s.*, f.path FROM symbols s JOIN files f ON f.id=s.file_id WHERE s.file_id=?"
                    " AND s.name=? AND s.parent='' AND s.end > s.line + 1 LIMIT 1", (sym["file_id"], name)).fetchone()
                if inner:
                    body += "\n" + self.excerpt(inner, lines, follow=False)
                    break
        return body

    def fact_sheet(self, budget_tokens: int) -> str:
        """What the model is shown about this module. Also the yardstick its text is checked against."""
        d = self.dir
        # what the whole code base is: without it a small model names the module after whatever
        # library its files mention ("middleware for a Redux store")
        about = self.idx.conn().execute(
            "SELECT text FROM notes WHERE key='' AND kind='summary' AND layer!='llm' LIMIT 1").fetchone()
        out = [f"PROJECT {self.idx.name}" + (f": {clip(about['text'], 160)}" if about else ""),
               f"MODULE {d or '.'} ({len(self.files)} file{'s' if len(self.files) != 1 else ''})", "FILES"]
        for f in self.files[:25]:
            out.append(f"- {os.path.basename(f['path'])} ({f['nlines']} lines): {', '.join(self.tops[f['id']])}")
        if len(self.files) > 25:
            out.append(f"- … {len(self.files) - 25} more files")
        out.append("EXPORTED NAMES, most used first")
        for s in self.api[:20]:
            line = (f"- {s['name']} ({s['kind']}) {os.path.basename(s['path'])}:{s['line']}, "
                    f"used in {s['nfiles']} file{'s' if s['nfiles'] != 1 else ''}")
            if s["doc"]:
                line += f" — {clip(s['doc'], 120)}"
            out.append(line)
        if self.deps or self.ext:
            out.append("IMPORTS FROM")
            for k, n in self.deps.most_common(8):
                out.append(f"- {k or '.'}: {', '.join(self.dep_names[k][:6])}")
            if self.ext:
                out.append("- external packages: " + ", ".join(k for k, _ in self.ext.most_common(10)))
        if self.users:
            out.append("IMPORTED BY: " + ", ".join(f"{k or '.'} ({n})" for k, n in self.users.most_common(8)))
        text = "\n".join(out)
        used = est_tokens(text)
        code = []
        for s in self.api[:8]:
            if s["kind"] not in ("function", "class", "const", "method"):
                continue
            ex = self.excerpt(s)
            cost = est_tokens(ex) + 12
            if not ex or used + cost > budget_tokens:
                continue
            code.append(f"--- {os.path.basename(s['path'])}:{s['line']} {s['name']}\n{ex}")
            used += cost
        if code:
            text += "\nCODE (beginning of the most used definitions)\n" + "\n".join(code)
        return text

    def undocumented(self, limit: int) -> list:
        return [s for s in self.api if not s["doc"] and s["kind"] in ("function", "class", "const", "method")][:limit]

    def plain_purpose(self) -> str:
        """Used when nothing better is known: says only what the index can vouch for."""
        names = [f"`{s['name']}`" for s in self.api[:4]]
        if not names:
            return ""
        top = self.api[0]
        used = f"; `{top['name']}` is used in {top['nfiles']} file{'s' if top['nfiles'] != 1 else ''}" if top["nfiles"] else ""
        return f"Defines {', '.join(names)}{used}."


# ── model-written prose, checked ──────────────────────────────────
BRIEF_PROMPT = """You document one module of a codebase for a developer who has never seen it.
Use only the LISTING in the user message. Do not guess. Do not mention anything that is not in the listing.

Reply in exactly this form and nothing else:
PURPOSE: one or two plain sentences saying what this module is for. The PROJECT line is background: do not repeat it or the project's name.
- three to five short points on how it works or how it is used, one per line
Put code names in `backticks`, spelled exactly as in the listing. No headings, no praise, no advice."""

API_PROMPT = """Each "### name" block below shows one definition. For each, write one line: the name, a colon,
then at most 20 plain words saying what it does, based only on the code shown. Example of the form:
parseDate: Turns an ISO date string into a Date, or returns null when it is not valid.
If the code shown is not enough to tell, write the name, a colon and a question mark.
One line per definition, in the same order, nothing else."""

OVERVIEW_PROMPT = """You describe the architecture of a codebase from the LISTING of its modules in the user message.
Use only the listing. Do not guess.

Reply in exactly this form and nothing else:
SUMMARY: two or three plain sentences on what the code base contains and how it is split up.
- three to six short points, one per line, on which module does what and which depends on which
Put module paths in `backticks`, spelled exactly as in the listing. No headings, no praise, no advice."""

_TICK = re.compile(r"`([^`\n]{1,80})`")
_CODEISH = re.compile(r"\b(?:[a-z]+[A-Z][A-Za-z0-9]*|[A-Za-z]+_[A-Za-z0-9_]+|[A-Z][a-z0-9]+[A-Z][A-Za-z0-9]*)\b")
_PATHISH = re.compile(r"[\w@.-]+(?:/[\w@.-]+)+")
_WORD = re.compile(r"[A-Za-z_$][\w$]*")


# words with a capital inside that are ordinary prose, not names of this code base
_PROSE_WORDS = {"javascript", "typescript", "ecmascript", "nodejs", "github", "gitlab", "devtools", "websocket",
                "websockets", "webassembly", "openapi", "graphql", "localstorage", "sessionstorage", "indexeddb"}


def _unknown_names(text: str, sheet_words: set[str], sheet: str) -> list[str]:
    """Code names and paths the text mentions that the model was never shown.

    A name in `backticks` must be in the fact sheet exactly. A capitalised word in running text
    ("DevTools", "JavaScript") only has to appear in it in some spelling, or be an ordinary word."""
    bad = []
    ticked = [m.group(1) for m in _TICK.finditer(text)]
    plain = _TICK.sub(" ", text)
    low_sheet = None
    for n in ticked + _CODEISH.findall(plain) + _PATHISH.findall(plain):
        strict = n in ticked
        n = n.strip().strip("()").rstrip(".,;:")
        if not n or n in sheet:
            continue
        parts = _WORD.findall(n)
        if parts and all(p in sheet_words or len(p) < 3 for p in parts):
            continue
        if not strict and "/" not in n:
            if low_sheet is None:
                low_sheet = sheet.lower()
            if n.lower() in _PROSE_WORDS or n.lower() in low_sheet:
                continue
        if not strict and re.fullmatch(r"[a-z]+/[a-z]+", n) and n.split("/")[0] + "/" not in sheet:
            continue            # "read/write", "client/server": prose, not a path under a directory we listed
        if n not in bad:
            bad.append(n)
    return bad


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+(?=[A-Z`])", text.strip()) if s.strip()]


def parse_brief(raw: str, sheet: str, head: str = "PURPOSE") -> dict:
    """Read the PURPOSE/bullets reply of a small model and keep only what the fact sheet supports."""
    words = set(_WORD.findall(sheet))
    purpose, bullets, dropped = "", [], []
    for ln in raw.replace("\r", "").split("\n"):
        ln = ln.strip()
        if not ln or ln.startswith("```"):
            continue
        m = re.match(rf"^\**(?:{head}|PURPOSE|SUMMARY)\**\s*[:\-—]\s*(.+)$", ln, re.I)
        if m and not purpose:
            purpose = m.group(1).strip().strip("*")
            continue
        m = re.match(r"^(?:[-*•]|\d+[.)])\s+(.+)$", ln)
        if m:
            bullets.append(m.group(1).strip())
        elif not purpose and not bullets and len(ln) > 15 and " " in ln and not ln.endswith(":"):
            purpose = ln            # a model that skipped the label
    kept_purpose = []
    for s in _sentences(purpose)[:3]:
        bad = _unknown_names(s, words, sheet)
        (dropped if bad else kept_purpose).append(s if not bad else f"{s}  [unknown: {', '.join(bad)}]")
    kept = []
    for b in bullets[:6]:
        bad = _unknown_names(b, words, sheet)
        if bad or len(b) < 12:
            dropped.append(f"{b}  [unknown: {', '.join(bad)}]" if bad else b)
        else:
            kept.append(clip(b, 320))
    return {"purpose": clip(" ".join(kept_purpose), 420), "how": kept, "dropped": dropped}


def parse_api_lines(raw: str, names: list[str], shown: str) -> tuple[dict, list]:
    words = set(_WORD.findall(shown))
    want = set(names)
    out, dropped = {}, []
    for ln in raw.replace("\r", "").split("\n"):
        # small models copy a placeholder from the instructions ("NAME: persist: ...") or echo the "###"
        ln = re.sub(r"^[\s\-*•#\d.)]*(?:NAME|name|Name)\s*:\s*", "", ln.strip())
        m = re.match(r"^[\s\-*•#\d.)]*`?\**([A-Za-z_$][\w$.]*)\**`?\s*(?:\([^)]*\))?\s*[:—]\s*(.+)$", ln)
        if not m or m.group(1) not in want or m.group(1) in out:
            continue
        text = m.group(2).strip().strip("*")
        if text in ("?", "") or text.lower().startswith(("unclear", "not enough", "unknown", "cannot")):
            continue
        bad = _unknown_names(text, words, shown)
        if bad:
            dropped.append(f"{m.group(1)}: {text}  [unknown: {', '.join(bad)}]")
            continue
        out[m.group(1)] = clip(text, 200)
    return out, dropped


def _ask(llm, system: str, user: str, max_tokens: int) -> str:
    from .chat import strip_reasoning
    return strip_reasoning(llm.complete([{"role": "system", "content": system},
                                         {"role": "user", "content": user}], max_tokens=max_tokens))


def _write_module_prose(mod: _Module, sheet: str, llm, budget: int, with_api: bool, report: dict) -> dict:
    entry = parse_brief(_ask(llm, BRIEF_PROMPT, "LISTING\n" + sheet, 420), sheet)
    report["model_calls"] += 1
    api: dict = {}
    todo = mod.undocumented(10) if with_api else []
    batch, shown, used = [], "", 0

    def flush():
        nonlocal batch, shown, used
        if not batch:
            return
        raw = _ask(llm, API_PROMPT, shown, 60 + 40 * len(batch))
        report["model_calls"] += 1
        got, bad = parse_api_lines(raw, [s["name"] for s in batch], shown + sheet)
        api.update(got)
        entry["dropped"] += bad
        batch, shown, used = [], "", 0

    for s in todo:
        block = f"### {s['name']}\n{mod.excerpt(s, 14)}\n"
        cost = est_tokens(block)
        if batch and used + cost > budget:
            flush()
        batch.append(s)
        shown += block
        used += cost
    flush()
    entry["api"] = api
    return entry


def _module_page(mod: _Module, purpose: str, doc: dict | None = None, footer: str = "") -> str:
    d = mod.dir
    doc = doc or {}
    out = [f"# `{d or '.'}`", ""]
    if purpose:
        out += [purpose, ""]
    if doc.get("how"):
        out += ["## How it works", ""] + [f"- {b}" for b in doc["how"]] + [""]
    out += ["## Files", "", "| File | Lines | Main symbols |", "|---|---:|---|"]
    for f in mod.files:
        out.append(f"| `{os.path.basename(f['path'])}` | {f['nlines']} | "
                   f"{', '.join(f'`{t}`' for t in mod.tops[f['id']])} |")
    if mod.api:
        out += ["", "## Public API", ""]
        written = doc.get("api") or {}
        for s in mod.api:
            used = f" — used in {s['nfiles']} file{'s' if s['nfiles'] != 1 else ''}" if s["nfiles"] else ""
            out.append(f"- **`{s['name']}`** ({s['kind']}) — `{s['path']}:{s['line']}`{used}")
            sig = clip(s["sig"] or "", 140)
            if sig and sig != s["name"] and s["kind"] in ("function", "class", "interface", "type"):
                out.append(f"  `{sig.replace('`', '')}`")
            if s["doc"]:
                out.append(f"  {clip(s['doc'], 200)}")
            elif written.get(s["name"]):
                out.append(f"  {written[s['name']]}")
    if mod.deps or mod.ext:
        out += ["", "## Depends on", ""]
        out += [f"- [`{k or '.'}`]({_slug(k)}.md) ({n} import{'s' if n != 1 else ''})"
                for k, n in mod.deps.most_common(15)]
        if mod.ext:
            out.append("- external: " + ", ".join(f"`{k}`" for k, _ in mod.ext.most_common(12)))
    if mod.users:
        out += ["", "## Used by", ""]
        out += [f"- [`{k or '.'}`]({_slug(k)}.md) ({n} import{'s' if n != 1 else ''})"
                for k, n in mod.users.most_common(15)]
    if footer:
        out += ["", "---", "", footer]
    return "\n".join(out) + "\n"


def _load_cache(out_dir: str) -> dict:
    try:
        with open(os.path.join(out_dir, CACHE_FILE), encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and data.get("version") == CACHE_VERSION:
            data.setdefault("modules", {})
            return data
    except (OSError, ValueError):
        pass
    return {"version": CACHE_VERSION, "modules": {}}


def _hash(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8", "replace")).hexdigest()[:16]


def sheet_budget(context_tokens: int) -> int:
    """Tokens of listing shown to the model per call: under a third of its window, never huge."""
    return max(500, min(2600, int(context_tokens * 0.3)))


def stale_modules(idx: Index, out_dir: str, max_modules: int = 80, context_tokens: int = 8192) -> dict:
    """Which pages' model-written text no longer matches the code: {'stale': [...], 'missing': [...]}."""
    cache = _load_cache(out_dir)
    budget = sheet_budget(context_tokens)
    stale, missing = [], []
    for d in _modules(idx, max_modules):
        entry = cache["modules"].get(d)
        if not entry:
            missing.append(d)
        elif entry.get("hash") != _hash(_Module(idx, d).fact_sheet(budget)):
            stale.append(d)
    return {"stale": stale, "missing": missing}


def generate(idx: Index, out_dir: str, llm=None, max_modules: int = 80, context_tokens: int = 8192,
             api: bool = True, progress=None, force: bool = False) -> DocsResult:
    """Write the Markdown site. With `llm`, also (re)write the prose of modules whose code changed.

    `context_tokens` is the model's context window; the listing shown per call is sized from it.
    `progress(done, total, label)` is called as modules are processed.
    """
    harvest_summaries(idx)
    c = idx.conn()
    os.makedirs(os.path.join(out_dir, "modules"), exist_ok=True)
    harvested = {r["key"]: r["text"] for r in c.execute(
        "SELECT key, text FROM notes WHERE kind='summary' AND layer != 'llm'")}
    cache = _load_cache(out_dir)
    budget = sheet_budget(context_tokens)
    report = {"modules": 0, "model_calls": 0, "written": [], "reused": [], "stale": [], "failed": [],
              "dropped_statements": 0, "model": getattr(llm, "model", "") if llm else ""}
    written = []
    mods = _modules(idx, max_modules)
    purposes: dict[str, str] = {}
    edges: Counter = Counter()
    for i, d in enumerate(mods):
        if progress:
            progress(i, len(mods) + 1, d or ".")
        mod = _Module(idx, d)
        sheet = mod.fact_sheet(budget)
        h = _hash(sheet)
        entry = cache["modules"].get(d)
        fresh = bool(entry) and entry.get("hash") == h
        if llm is not None and (force or not fresh):
            try:
                entry = _write_module_prose(mod, sheet, llm, budget, api, report)
                entry.update(hash=h, model=report["model"])
                report["dropped_statements"] += len(entry["dropped"])
                cache["modules"][d] = entry
                fresh = True
                report["written"].append(d)
                _save_cache(out_dir, cache)        # keep what is done if a later call fails
            except Exception as e:                  # endpoint down, timeout, bad reply: keep going
                report["failed"].append(f"{d or '.'}: {type(e).__name__}: {clip(str(e), 120)}")
        elif entry and fresh:
            report["reused"].append(d)
        if entry and not fresh:
            report["stale"].append(d)
        doc = entry or {}
        purpose = doc.get("purpose") or harvested.get(d) or mod.plain_purpose()
        purposes[d] = purpose
        for k, n in mod.deps.items():
            if k in mods:
                edges[(d, k)] += n
        footer = ""
        if doc.get("purpose") or doc.get("how") or doc.get("api"):
            footer = (f"*Structure and locations come from the code index. The description, “How it works” and "
                      f"undocumented API lines were written by `{doc.get('model') or 'a model'}` from this module's "
                      f"listing; statements naming code outside the listing were removed.*")
            if not fresh:
                footer += "\n\n*The code of this module changed after that text was written.*"
        path = os.path.join(out_dir, "modules", _slug(d) + ".md")
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(_module_page(mod, purpose, doc, footer))
        written.append(path)
    report["modules"] = len(mods)

    # overview
    nfiles = c.execute("SELECT COUNT(*) FROM files").fetchone()[0]
    nsyms = c.execute("SELECT COUNT(*) FROM symbols").fetchone()[0]
    langs = c.execute("SELECT lang, COUNT(*) n FROM files GROUP BY lang ORDER BY n DESC").fetchall()
    per_dir: Counter = Counter()
    for r in c.execute("SELECT path FROM files WHERE role=? AND lang NOT IN ('md', 'html')", (ROLE_SOURCE,)):
        per_dir[os.path.dirname(r["path"])] += 1
    listing = [f"PROJECT {idx.name}: {nfiles} files, {len(mods)} modules"]
    if harvested.get(""):
        listing.append("README says: " + harvested[""])
    listing.append("MODULES")
    shown_mods = sorted(mods, key=lambda d: -per_dir[d])[:40]
    for d in sorted(shown_mods):
        listing.append(f"- {d or '.'} ({per_dir[d]} files): {clip(purposes.get(d, ''), 160)}")
    if edges:
        listing.append("IMPORTS BETWEEN MODULES")
        for (a, b), n in edges.most_common(30):
            listing.append(f"- {a or '.'} imports from {b or '.'} ({n})")
    listing_text = "\n".join(listing)
    while est_tokens(listing_text) > budget and len(listing) > 4:
        listing.pop()
        listing_text = "\n".join(listing)
    oh = _hash(listing_text)
    over = cache.get("overview")
    if progress:
        progress(len(mods), len(mods) + 1, "overview")
    if llm is not None and len(mods) > 1 and (force or not over or over.get("hash") != oh):
        try:
            got = parse_brief(_ask(llm, OVERVIEW_PROMPT, "LISTING\n" + listing_text, 480), listing_text, "SUMMARY")
            report["model_calls"] += 1
            report["dropped_statements"] += len(got["dropped"])
            over = {"hash": oh, "summary": got["purpose"], "points": got["how"], "dropped": got["dropped"],
                    "model": report["model"]}
            cache["overview"] = over
        except Exception as e:
            report["failed"].append(f"overview: {type(e).__name__}: {clip(str(e), 120)}")
    _save_cache(out_dir, cache)

    out = [f"# {idx.name}", ""]
    if harvested.get(""):
        out += [harvested[""], ""]
    out += [f"{nfiles} files ({', '.join(f'{l[0]} {l[1]}' for l in langs[:6])}), {nsyms} symbols. "
            "Generated from the code index; every location can be checked with `intelligraph show`.", ""]
    if over and (over.get("summary") or over.get("points")):
        out += ["## Architecture", ""]
        if over.get("summary"):
            out += [over["summary"], ""]
        out += [f"- {p}" for p in over.get("points", [])]
        out += ["", f"*Written by `{over.get('model') or 'a model'}` from the module list below and checked "
                    "against it.*", ""]
    pkgs = c.execute("SELECT name, dir FROM packages WHERE name != '' ORDER BY dir").fetchall()
    if len(pkgs) > 1:
        out += ["## Packages", ""] + [f"- `{p['name']}` — `{p['dir'] or '.'}`" for p in pkgs[:40]] + [""]
    out += ["## Modules", "", "| Module | Files | Purpose |", "|---|---:|---|"]
    for d in mods:
        out.append(f"| [`{d or '.'}`](modules/{_slug(d)}.md) | {per_dir[d]} | {_table_text(purposes.get(d, ''), 220)} |")
    hubs = c.execute(
        "SELECT s.qname, s.kind, s.nfiles, s.line, s.doc, f.path FROM symbols s JOIN files f ON f.id=s.file_id"
        " WHERE f.role=0 AND s.parent='' AND s.nfiles > 1 ORDER BY s.nfiles DESC LIMIT 40").fetchall()
    if hubs:
        def note(h):                       # the doc comment, else the model's line for it (already checked)
            d = os.path.dirname(h["path"]) or "."
            written_api = {} if d in report["stale"] else (cache["modules"].get(d) or {}).get("api") or {}
            return _table_text(h["doc"] or written_api.get(h["qname"]) or "", 130)
        notes = [note(h) for h in hubs]
        with_notes = any(notes)            # no empty column when nothing is documented
        out += ["", "## Most-used symbols", "",
                "| Symbol | Kind | Defined at | Used in |" + (" Notes |" if with_notes else ""),
                "|---|---|---|---:|" + ("---|" if with_notes else "")]
        for h, doc in zip(hubs, notes):
            out.append(f"| `{h['qname']}` | {h['kind']} | `{h['path']}:{h['line']}` | {h['nfiles']} files |"
                       + (f" {doc} |" if with_notes else ""))
    flows = [n["text"] for n in c.execute("SELECT text FROM notes WHERE kind='flow' LIMIT 8")]
    if flows:
        out += ["", "## Main execution flows", ""] + [f"- {f}" for f in flows]
    path = os.path.join(out_dir, "README.md")
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(out) + "\n")
    written.insert(0, path)

    # model-written purposes also feed `map` (replaced on every run, so never stale there)
    with idx._write_lock:
        c.execute("DELETE FROM notes WHERE kind='summary' AND layer='llm'")
        c.executemany("INSERT INTO notes VALUES(?, 'summary', ?, 'llm')",
                      [(d, e["purpose"]) for d, e in cache["modules"].items()
                       if e.get("purpose") and d not in harvested and d in mods and d not in report["stale"]])
        c.commit()
    return DocsResult(written, report)


def _table_text(text: str, width: int) -> str:
    """Text for a table cell: the first sentence when that fits, else cut at a word, never mid-word."""
    text = " ".join((text or "").split())
    if len(text) > width:
        first = re.match(r"(.+?[.!?])\s", text + " ")
        if first and len(first.group(1)) <= width:
            text = first.group(1)
        else:
            text = text[:width].rsplit(" ", 1)[0].rstrip(",;:—-") + "…"
    return text.replace("|", "\\|")


def _save_cache(out_dir: str, cache: dict):
    tmp = os.path.join(out_dir, CACHE_FILE + ".tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(cache, f, indent=1, sort_keys=True)
        f.write("\n")
    os.replace(tmp, os.path.join(out_dir, CACHE_FILE))
