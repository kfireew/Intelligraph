"""Documentation generated from the index.

`harvest_summaries` runs with every build: it collects the one-line purpose of
each package/directory from what the repository already says about itself
(package.json descriptions, README openings, Python module docstrings) and
stores them as notes, which `map` then shows.

`generate` writes a small Markdown site: an overview, one page per module
(directory) with its public API, dependencies and dependents, and a glossary
of the most-used symbols. Everything is derived from the index, so every
statement is checkable; with `llm` given, a short model-written summary is
added on top of each module page (and cached as a note).
"""

from __future__ import annotations

import json
import os
import re
from collections import Counter, defaultdict

from .index import ROLE_SOURCE, Index, read_text
from .textutil import clip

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
def _modules(idx: Index, max_modules: int = 80) -> list[str]:
    """Directories worth a page: they directly contain source files."""
    c = idx.conn()
    counts: Counter = Counter()
    for r in c.execute("SELECT path FROM files WHERE role=? AND lang != 'md'", (ROLE_SOURCE,)):
        counts[os.path.dirname(r["path"])] += 1
    mods = [d for d, n in counts.items() if n >= 1]
    mods.sort(key=lambda d: (-counts[d], d))
    return sorted(mods[:max_modules])


def _slug(d: str) -> str:
    return (d or "root").replace("/", "__").replace(".", "_")


def _module_page(idx: Index, d: str, summary: str) -> str:
    c = idx.conn()
    like = (d + "/%") if d else "%"
    files = [r for r in c.execute("SELECT * FROM files WHERE path LIKE ? AND role=? AND lang != 'md' ORDER BY path",
                                  (like, ROLE_SOURCE)) if os.path.dirname(r["path"]) == d]
    fids = [f["id"] for f in files]
    marks = ",".join("?" * len(fids)) or "NULL"
    out = [f"# `{d or '.'}`", ""]
    if summary:
        out += [summary, ""]
    out += ["## Files", "", "| File | Lines | Main symbols |", "|---|---:|---|"]
    for f in files:
        tops = [r["name"] for r in c.execute(
            "SELECT name FROM symbols WHERE file_id=? AND parent='' GROUP BY name ORDER BY exported DESC, MAX(nfiles) DESC, MIN(line)"
            " LIMIT 6", (f["id"],))]
        out.append(f"| `{os.path.basename(f['path'])}` | {f['nlines']} | {', '.join(f'`{t}`' for t in tops)} |")
    api = c.execute(
        f"SELECT s.*, f.path FROM symbols s JOIN files f ON f.id=s.file_id WHERE s.file_id IN ({marks})"
        " AND s.parent='' AND s.exported=1 ORDER BY s.nfiles DESC, f.path, s.line LIMIT 60", fids).fetchall()
    if api:
        out += ["", "## Public API", ""]
        for s in api:
            used = f" — used in {s['nfiles']} file{'s' if s['nfiles'] != 1 else ''}" if s["nfiles"] else ""
            out.append(f"- **`{s['name']}`** ({s['kind']}) — `{s['path']}:{s['line']}`{used}")
            sig = clip(s["sig"] or "", 140)
            if sig and sig != s["name"] and s["kind"] in ("function", "class", "interface", "type"):
                out.append(f"  `{sig.replace('`', '')}`")
            if s["doc"]:
                out.append(f"  {clip(s['doc'], 200)}")
    deps: Counter = Counter()
    for r in c.execute(f"SELECT f.path FROM imports i JOIN files f ON f.id=i.target WHERE i.file_id IN ({marks})", fids):
        dd = os.path.dirname(r["path"])
        if dd != d:
            deps[dd] += 1
    ext: Counter = Counter()
    for r in c.execute(f"SELECT spec FROM imports WHERE target IS NULL AND file_id IN ({marks})", fids):
        if not r["spec"].startswith("."):
            ext[r["spec"]] += 1
    users: Counter = Counter()
    for r in c.execute(f"SELECT f.path FROM imports i JOIN files f ON f.id=i.file_id WHERE i.target IN ({marks})", fids):
        dd = os.path.dirname(r["path"])
        if dd != d:
            users[dd] += 1
    if deps or ext:
        out += ["", "## Depends on", ""]
        out += [f"- [`{k or '.'}`]({_slug(k)}.md) ({n} import{'s' if n != 1 else ''})" for k, n in deps.most_common(15)]
        if ext:
            out.append("- external: " + ", ".join(f"`{k}`" for k, _ in ext.most_common(12)))
    if users:
        out += ["", "## Used by", ""]
        out += [f"- [`{k or '.'}`]({_slug(k)}.md) ({n} import{'s' if n != 1 else ''})" for k, n in users.most_common(15)]
    return "\n".join(out) + "\n"


SUMMARY_PROMPT = (
    "You write one short paragraph (2-3 sentences, plain words) saying what this code module is for, "
    "based only on the listing below. Mention its most important exported names. No guessing beyond "
    "the listing, no marketing language, no headings."
)


def generate(idx: Index, out_dir: str, llm=None, max_modules: int = 80) -> list[str]:
    harvest_summaries(idx)
    c = idx.conn()
    os.makedirs(os.path.join(out_dir, "modules"), exist_ok=True)
    summaries = {r["key"]: r["text"] for r in c.execute("SELECT key, text FROM notes WHERE kind='summary'")}
    written = []
    mods = _modules(idx, max_modules)
    for d in mods:
        page = _module_page(idx, d, summaries.get(d, ""))
        if llm is not None and d not in summaries:
            try:
                from .chat import strip_reasoning
                text = strip_reasoning(llm.complete(
                    [{"role": "system", "content": SUMMARY_PROMPT}, {"role": "user", "content": page[:6000]}],
                    max_tokens=160))
                if text:
                    summaries[d] = clip(" ".join(text.split()), 400)
                    with idx._write_lock:
                        c.execute("INSERT INTO notes VALUES(?, 'summary', ?, 'llm')", (d, summaries[d]))
                        c.commit()
                    page = _module_page(idx, d, summaries[d])
            except Exception:
                pass
        path = os.path.join(out_dir, "modules", _slug(d) + ".md")
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(page)
        written.append(path)
    # overview
    nfiles = c.execute("SELECT COUNT(*) FROM files").fetchone()[0]
    nsyms = c.execute("SELECT COUNT(*) FROM symbols").fetchone()[0]
    langs = c.execute("SELECT lang, COUNT(*) n FROM files GROUP BY lang ORDER BY n DESC").fetchall()
    out = [f"# {idx.name}", ""]
    if summaries.get(""):
        out += [summaries[""], ""]
    out += [f"{nfiles} files ({', '.join(f'{l[0]} {l[1]}' for l in langs[:6])}), {nsyms} symbols. "
            "Generated from the code index; every location can be checked with `intelligraph show`.", ""]
    pkgs = c.execute("SELECT name, dir FROM packages WHERE name != '' ORDER BY dir").fetchall()
    if len(pkgs) > 1:
        out += ["## Packages", ""] + [f"- `{p['name']}` — `{p['dir'] or '.'}`" for p in pkgs[:40]] + [""]
    out += ["## Modules", "", "| Module | Files | Purpose |", "|---|---:|---|"]
    per_dir: Counter = Counter()
    for r in c.execute("SELECT path FROM files WHERE role=? AND lang != 'md'", (ROLE_SOURCE,)):
        per_dir[os.path.dirname(r["path"])] += 1
    for d in mods:
        out.append(f"| [`{d or '.'}`](modules/{_slug(d)}.md) | {per_dir[d]} | {clip(summaries.get(d, ''), 140)} |")
    hubs = c.execute(
        "SELECT s.qname, s.kind, s.nfiles, s.line, s.doc, f.path FROM symbols s JOIN files f ON f.id=s.file_id"
        " WHERE f.role=0 AND s.parent='' AND s.nfiles > 1 ORDER BY s.nfiles DESC LIMIT 40").fetchall()
    if hubs:
        out += ["", "## Most-used symbols", "", "| Symbol | Kind | Defined at | Used in | Notes |", "|---|---|---|---:|---|"]
        for h in hubs:
            doc = clip(h["doc"] or "", 90).replace("|", "\\|")
            out.append(f"| `{h['qname']}` | {h['kind']} | `{h['path']}:{h['line']}` | {h['nfiles']} files | {doc} |")
    flows = [n["text"] for n in c.execute("SELECT text FROM notes WHERE kind='flow' LIMIT 8")]
    if flows:
        out += ["", "## Main execution flows", ""] + [f"- {f}" for f in flows]
    path = os.path.join(out_dir, "README.md")
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(out) + "\n")
    written.insert(0, path)
    return written
