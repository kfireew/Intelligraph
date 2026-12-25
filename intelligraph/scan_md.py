"""Markdown: headings become `section` symbols so documentation is searchable
through the same index as code."""

from __future__ import annotations

import re

from .scan_js import FileScan, Sym

_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_FENCE = re.compile(r"^\s*(```|~~~)")
_CLEAN = re.compile(r"[`*_\[\]]|\(https?://[^)]*\)|<[^>]+>")


def scan(text: str, lang: str = "md") -> FileScan:
    lines = text.split("\n")
    n = len(lines)
    heads = []
    fenced = False
    for i, ln in enumerate(lines):
        if _FENCE.match(ln):
            fenced = not fenced
            continue
        if fenced:
            continue
        m = _HEADING.match(ln)
        if m:
            title = _CLEAN.sub("", m.group(2)).strip()
            if title:
                heads.append((i, len(m.group(1)), title[:120]))
    symbols = []
    stack: list[tuple] = []
    for k, (i, level, title) in enumerate(heads):
        end = n
        for j, lvl, _ in heads[k + 1:]:
            if lvl <= level:
                end = j
                break
        while end > i + 1 and not lines[end - 1].strip():
            end -= 1
        while stack and stack[-1][0] >= level:
            stack.pop()
        first = ""
        for ln in lines[i + 1:min(end, i + 12)]:
            s = ln.strip()
            if s and not s.startswith(("#", "```", "~~~", "|", "<", "![", "---")):
                first = _CLEAN.sub("", s)[:160]
                break
        symbols.append(Sym(name=title, kind="section", line=i + 1, end=end, parent="",
                           sig="#" * level + " " + title, doc=first, exported=True))
        stack.append((level, title))
    starts, acc = [], 0
    for ln in lines:
        starts.append(acc)
        acc += len(ln) + 1
    return FileScan(lang="md", nlines=n, symbols=symbols, imports=[], exports={}, code="", line_starts=starts)
