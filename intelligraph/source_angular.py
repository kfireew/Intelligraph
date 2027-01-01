"""Angular templates as a source.

In an Angular application most uses of a component are not in TypeScript at all: they are a tag in
another component's template (`<app-user-card>`), and directives and pipes are used the same way
(`<button appTooltip>`, `{{ total | money }}`). No import names them when the application is built
from NgModules, so neither the built-in reader nor the outside graphs see these uses.

This source reads every `@Component`, `@Directive` and `@Pipe` declaration, then every template
(`templateUrl` files and inline `template:` strings), and records a usage for each tag, attribute
and pipe that is declared in the repository. A template file becomes a file of the index, so the
usage points at the exact line. An attribute on such a tag that has the name of a member of its
class (`<app-card [title]="t" (closed)="x()">`) is a usage of that input or output: renaming an
input has to change every template that sets it.

It needs nothing but the checkout. What it cannot know is which module a template is compiled in:
when two components declare the same selector, the one nearest in the directory tree is taken.
"""
from __future__ import annotations

import json
import os
import re
import zlib

from .index import LAYER_FILE_MTIME, MAX_FILE_BYTES, ROLE_TEST, Index
from .sources import Facts, Source, clear_facts, counts, plural, register

NAME = "ng"
_DECORATOR = re.compile(r"@(Component|Directive|Pipe)\s*\(")
_CLASS_AFTER = re.compile(r"\s*(?:@\w+(?:\([^()]*\))?\s*)*(?:export\s+)?(?:default\s+)?(?:abstract\s+)?class\s+([A-Za-z_$][\w$]*)")
_STR = r"""(?:'((?:[^'\\\n]|\\.)*)'|"((?:[^"\\\n]|\\.)*)"|`((?:[^`\\]|\\.)*)`)"""
_SELECTOR = re.compile(r"\bselector\s*:\s*" + _STR)
_PIPE_NAME = re.compile(r"\bname\s*:\s*" + _STR)
_TEMPLATE_URL = re.compile(r"\btemplateUrl\s*:\s*" + _STR)
_TEMPLATE = re.compile(r"\btemplate\s*:\s*" + _STR)
_SEL_PART = re.compile(r"^([A-Za-z][\w-]*)?((?:\[[^\]]+\])*)$")
_SEL_ATTR = re.compile(r"\[\s*([^\]=~|^$*\s]+)")
_TAG_OPEN = re.compile(r"<([A-Za-z][\w:-]*)")
_ATTR = re.compile(r"""([^\s=>"'/]+)(?:\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+))?""")
_PIPE_USE = re.compile(r"(?<!\|)\|(?!\|)\s*([A-Za-z_$][\w$]*)")
_NOT = re.compile(r":not\([^)]*\)|:host\b|::?[\w-]+(?:\([^)]*\))?")
# attribute names of plain HTML: a selector built on one of them says nothing about who is used
_PLAIN_ATTRS = frozenset("""class id style href src type name value title alt for role disabled hidden checked
selected readonly required placeholder tabindex target rel lang dir width height colspan rowspan""".split())


def _str(m) -> str:
    return next((g for g in m.groups()[-3:] if g is not None), "")


def _balanced(text: str, start: int) -> int:
    """Index just after the `)` that closes the `(` at `start`; strings and comments are skipped."""
    depth, i, n = 0, start, len(text)
    while i < n:
        ch = text[i]
        if ch in "'\"`":
            i += 1
            while i < n and text[i] != ch:
                i += 2 if text[i] == "\\" else 1
        elif ch == "/" and text[i:i + 2] == "//":
            j = text.find("\n", i)
            i = n if j < 0 else j
        elif ch == "/" and text[i:i + 2] == "/*":
            j = text.find("*/", i + 2)
            i = n if j < 0 else j + 1
        elif ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return -1


def parse_selector(selector: str) -> list:
    """`app-card, button[appBtn]` -> [("el", "app-card", ""), ("attr", "appBtn", "button")]."""
    out = []
    for part in _NOT.sub("", selector).split(","):
        part = part.strip()
        m = _SEL_PART.match(part)
        if not m or not part:
            continue
        tag, attrs = m.group(1) or "", m.group(2) or ""
        if not attrs:
            out.append(("el", tag, ""))
            continue
        # `a[appLink][routerLink]` needs both attributes; the first one that is not plain HTML names the directive
        own = [a for a in _SEL_ATTR.findall(attrs) if a.lower() not in _PLAIN_ATTRS and not a.startswith(("aria-", "data-"))]
        if own:
            out.append(("attr", own[0], tag))
    return out


def template_uses(text: str, first_line: int = 1) -> list:
    """Every tag, attribute name and pipe name of a template, with its line:
    [(line, "el"|"attr"|"pipe", name, tag)]."""
    out = []
    text = _blank(text, "<!--", "-->")
    line_at = _LineIndex(text, first_line)
    markup = _blank(text, "{{", "}}")             # `{{ a <b }}` is an expression, not a tag
    pos = 0
    while True:
        m = _TAG_OPEN.search(markup, pos)
        if not m:
            break
        tag = m.group(1)
        out.append((line_at(m.start()), "el", tag, tag))
        i, n = m.end(), len(markup)
        while i < n and markup[i] != ">":         # attributes, up to the `>` that is not inside quotes
            a = _ATTR.match(markup, i)
            if a and a.end() > i:
                raw = a.group(1)
                name = raw.lstrip("*").strip("[]()")
                # `#search` names the element for the template and `@fade` is an animation: neither is a directive
                if name and raw[0] not in "#@" and "." not in name and name[0].isalpha():
                    out.append((line_at(a.start()), "attr", name, tag))
                i = a.end()
            else:
                i += 1
        pos = i
    for m in _PIPE_USE.finditer(text):
        out.append((line_at(m.start()), "pipe", m.group(1), ""))
    return out


def _blank(text: str, opening: str, closing: str) -> str:
    """The text with every `opening … closing` stretch replaced by blanks of the same length (line
    breaks kept, so offsets and line numbers stay right). One pass; an unclosed stretch runs to the end."""
    if opening not in text:
        return text
    parts, pos = [], 0
    while True:
        a = text.find(opening, pos)
        if a < 0:
            parts.append(text[pos:])
            break
        b = text.find(closing, a + len(opening))
        b = len(text) if b < 0 else b + len(closing)
        parts.append(text[pos:a])
        parts.append("".join("\n" if ch == "\n" else " " for ch in text[a:b]))
        pos = b
    return "".join(parts)


class _LineIndex:
    def __init__(self, text: str, first: int):
        self.starts = [0]
        for i, ch in enumerate(text):
            if ch == "\n":
                self.starts.append(i + 1)
        self.first = first

    def __call__(self, offset: int) -> int:
        lo, hi = 0, len(self.starts) - 1
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if self.starts[mid] <= offset:
                lo = mid
            else:
                hi = mid - 1
        return lo + self.first


def read_declarations(text: str) -> list:
    """The Angular declarations of one TypeScript file:
    [{"cls", "line", "what", "selectors": [(how, name, tag)], "url", "inline": [(line, how, name, tag)]}]."""
    out = []
    for m in _DECORATOR.finditer(text):
        end = _balanced(text, m.end() - 1)
        if end < 0:
            break                 # unclosed: nothing after it can be read either (and no rescanning)
        cm = _CLASS_AFTER.match(text, end)
        if not cm:
            continue
        meta = text[m.end():end - 1]
        what = m.group(1)
        d = {"cls": cm.group(1), "line": text.count("\n", 0, cm.start(1)) + 1, "what": what,
             "selectors": [], "url": "", "inline": []}
        if what == "Pipe":
            pm = _PIPE_NAME.search(meta)
            if pm:
                d["selectors"].append(("pipe", _str(pm), ""))
        else:
            sm = _SELECTOR.search(meta)
            if sm:
                d["selectors"] = parse_selector(_str(sm))
        if what == "Component":
            um = _TEMPLATE_URL.search(meta)
            if um:
                d["url"] = _str(um)
            tm = _TEMPLATE.search(meta)
            if tm:
                g = next(i for i in (1, 2, 3) if tm.group(i) is not None)
                d["inline"] = template_uses(tm.group(g), text.count("\n", 0, m.end() + tm.start(g)) + 1)
        out.append(d)
    return out


def _closeness(a: str, b: str) -> int:
    pa, pb = a.split("/"), b.split("/")
    n = 0
    while n < min(len(pa), len(pb)) - 1 and pa[n] == pb[n]:
        n += 1
    return n


class AngularTemplates(Source):
    name = NAME
    title = "Angular templates"
    provides = ("templates", "usages")
    languages = ("angular",)
    order = 40
    version = 4

    def summary(self, stats: dict) -> str:
        if not stats.get("usages"):
            return "no component, directive or pipe of this repository is used in a template"
        return (f"{plural(stats['usages'], 'use')} in {plural(stats.get('templates', 0), 'template')} of "
                + counts(stats, ("components", "component"), ("directives", "directive"), ("pipes", "pipe"))
                + (f", {stats['bindings']} of them inputs and outputs set" if stats.get("bindings") else ""))

    def locate(self, idx: Index) -> str:
        c = idx.conn()
        if not c.execute("SELECT 1 FROM files WHERE lang IN ('ts','tsx') LIMIT 1").fetchone():
            return ""
        for r in c.execute("SELECT dir FROM packages UNION SELECT ''"):
            try:
                with open(os.path.join(idx.root, r[0] or "", "package.json"), encoding="utf-8", errors="replace") as f:
                    if '"@angular/core"' in f.read():
                        return idx.root
            except OSError:
                continue
        return ""

    def signature(self, idx: Index, where: str) -> str:
        c = idx.conn()
        crc = n = 0
        # every TypeScript file by path, time and size: a rename or an edit anywhere is seen
        for r in c.execute("SELECT path, mtime, size FROM files WHERE lang IN ('ts','tsx') AND mtime != ?"
                           " ORDER BY path", (LAYER_FILE_MTIME,)):
            crc = zlib.crc32(f"{r[0]}|{r[1]!r}|{r[2]}\n".encode(), crc)
            n += 1
        # every template a component names, also one that is not there yet
        for r in c.execute("SELECT path FROM source_cache WHERE source=? AND path LIKE '%.html' ORDER BY path", (NAME,)):
            try:
                st = os.stat(idx.abspath(r[0]))
                crc = zlib.crc32(f"{r[0]}|{st.st_mtime_ns}|{st.st_size}\n".encode(), crc)
            except OSError:
                crc = zlib.crc32(f"{r[0]}|-\n".encode(), crc)
        return f"{crc:08x}:{n}"

    def ingest(self, idx: Index, where: str) -> dict:
        with idx._write_lock:
            return self._ingest(idx)

    def _ingest(self, idx: Index) -> dict:
        c = idx.conn()
        cache = {r["path"]: (r["sig"], r["data"]) for r in
                 c.execute("SELECT path, sig, data FROM source_cache WHERE source=?", (NAME,))}
        # 1. declarations: only files that changed since the last pass are read again
        decls = {}                     # path -> [declaration]
        seen = set()
        in_tests = set()               # a stub declared in a test stands in for the real thing only in that test
        for r in c.execute("SELECT path, mtime, size, role FROM files WHERE lang IN ('ts','tsx') AND mtime != -1.0").fetchall():
            path, sig = r["path"], f"{r['mtime']!r}:{r['size']}"
            seen.add(path)
            if r["role"] == ROLE_TEST:
                in_tests.add(path)
            old = cache.get(path)
            if old and old[0] == sig:
                if old[1]:
                    decls[path] = json.loads(old[1])
                continue
            found = []
            try:
                with open(idx.abspath(path), encoding="utf-8", errors="replace") as f:
                    text = f.read()
                if "@Component" in text or "@Directive" in text or "@Pipe" in text:
                    found = read_declarations(text)
            except OSError:
                pass
            c.execute("INSERT OR REPLACE INTO source_cache VALUES(?,?,?,?)",
                      (NAME, path, sig, json.dumps(found) if found else ""))
            if found:
                decls[path] = found
        # 2. template files
        templates = {}                 # html path -> (owner path, owner class, uses, nlines)
        for path, ds in decls.items():
            for d in ds:
                if not d.get("url"):
                    continue
                url = str(d["url"]).replace("\\", "/")
                html = os.path.normpath(os.path.join(os.path.dirname(path), url)).replace("\\", "/")
                if (html == ".." or html.startswith("../") or os.path.isabs(html) or ":" in html
                        or not html.endswith((".html", ".htm")) or html in templates):
                    continue                # outside the repository, not a template, or read already
                seen.add(html)
                try:
                    s = os.stat(idx.abspath(html))
                    if s.st_size > MAX_FILE_BYTES:
                        raise OSError("too large")
                except OSError:
                    # not there (yet): remembered, so that its appearing changes the signature
                    c.execute("INSERT OR REPLACE INTO source_cache VALUES(?,?,?,?)", (NAME, html, "-", ""))
                    continue
                sig = f"{s.st_mtime_ns}:{s.st_size}"
                old = cache.get(html)
                if old and old[0] == sig and old[1]:
                    data = json.loads(old[1])
                else:
                    try:
                        with open(idx.abspath(html), encoding="utf-8", errors="replace") as f:
                            text = f.read()
                    except OSError:
                        continue
                    data = {"uses": template_uses(text), "nlines": text.count("\n") + 1, "size": s.st_size}
                    c.execute("INSERT OR REPLACE INTO source_cache VALUES(?,?,?,?)", (NAME, html, sig, json.dumps(data)))
                templates[html] = (path, d["cls"], data["uses"], data["nlines"], data["size"])
        for gone in set(cache) - seen:
            c.execute("DELETE FROM source_cache WHERE source=? AND path=?", (NAME, gone))
        # 3. what can be used in a template
        table = {"el": {}, "attr": {}, "pipe": {}}
        counts = {"Component": 0, "Directive": 0, "Pipe": 0}
        for path, ds in decls.items():
            for d in ds:
                counts[d["what"]] += 1
                for how, name, tag in d["selectors"]:
                    table[how].setdefault(name, []).append((path, d["cls"], tag))
        clear_facts(idx, NAME)
        if not decls:
            c.commit()
            return {"nothing": True}
        facts = Facts(idx, NAME)
        ambiguous = 0
        bound = [0]                    # inputs and outputs set in templates

        def record(fid, tpl_path, owner_path, owner, uses):
            nonlocal ambiguous
            # An element's attributes follow it in `uses`. What the element stands for (its component, and the
            # directives its attributes name) is collected first, because `[label]="x"` on it sets an input
            # of one of those, whichever order the attributes are written in.
            element: list = []             # [(line, attribute name)] of the element being read
            classes: list = []             # [(path, class)] it stands for

            def bind():
                for line, name in element:
                    for dpath, cls in classes:
                        if facts.usage(fid, line, owner, facts.files.get(dpath), cls, "template", member=name):
                            bound[0] += 1
                        else:
                            facts.unresolved -= 1      # most attributes are no input of anything: not a miss
                del element[:], classes[:]

            for line, how, name, tag in uses:
                if how != "attr":
                    bind()
                else:
                    element.append((line, name))
                cands = table[how].get(name)
                if not cands:
                    continue
                cands = [x for x in cands if (x[0] not in in_tests or x[0] == owner_path)
                         and (how != "attr" or not x[2] or x[2] == tag)]
                if not cands:
                    continue
                if len(cands) > 1:
                    best = max(_closeness(tpl_path, x[0]) for x in cands)
                    cands = [x for x in cands if _closeness(tpl_path, x[0]) == best]
                    if len(cands) > 3:
                        ambiguous += 1
                        continue
                for dpath, cls, _tag in cands:
                    if cls == owner and dpath == owner_path:
                        continue
                    facts.usage(fid, line, owner, facts.files.get(dpath), cls, "template")
                    if how != "pipe" and len(cands) == 1:
                        classes.append((dpath, cls))
            bind()

        # the names templates use, so that `usages app-card` and `find appTooltip` reach the class
        named: dict = {}
        for how in ("el", "attr", "pipe"):
            for name, cands in table[how].items():
                if how != "el" or "-" in name:
                    named.setdefault(name, set()).update((p, cls) for p, cls, _t in cands if p not in in_tests)
        for name, real in sorted(named.items()):
            if len(real) == 1:
                (p, cls), = real
                facts.note(name, "selector", f"{p}\t{cls}")
        selectors = facts.added["notes"]
        facts.added["notes"] = 0          # counted on their own line, they are names and not notes

        for html, (owner_path, owner, uses, nlines, size) in sorted(templates.items()):
            record(facts.file(html, "html", nlines=nlines, size=size), html, owner_path, owner, uses)
        inline = 0
        for path, ds in decls.items():
            for d in ds:
                if d.get("inline"):
                    inline += 1
                    record(facts.files.get(path), path, path, d["cls"], d["inline"])
        return facts.done(components=counts["Component"], directives=counts["Directive"], pipes=counts["Pipe"],
                          templates=len(templates) + inline, ambiguous=ambiguous, selectors=selectors,
                          bindings=bound[0])


register(AngularTemplates())
