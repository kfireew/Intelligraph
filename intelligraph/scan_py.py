"""Source scanner for Python (stdlib only, indentation based)."""

from __future__ import annotations

import re

from .scan_js import FileScan, Imp, Sym

_TOKEN_START = re.compile(r"#|[rRbBuUfF]{0,2}(\"\"\"|'''|\"|')")
_NON_NL = re.compile(r"[^\n]")
_DEF = re.compile(r"^(?P<indent>[ \t]*)(?P<async>async\s+)?(?P<kw>def|class)\s+(?P<name>[A-Za-z_]\w*)")
_ASSIGN = re.compile(r"^(?P<name>[A-Za-z_]\w*)\s*(?::[^=]+)?=(?!=)")
_IMPORT = re.compile(r"^[ \t]*import\s+(.+)$", re.M)
_FROM = re.compile(r"^[ \t]*from\s+([.\w]+)\s+import\s+(\([^)]*\)|[^\n]+)", re.M)
_ALL = re.compile(r"^__all__\s*=\s*[\[(]([^\])]*)[\])]", re.M | re.S)


def strip_code(text: str) -> str:
    """Blank comments and string contents, keeping offsets and newlines."""
    out = []
    pos = 0
    n = len(text)
    while True:
        m = _TOKEN_START.search(text, pos)
        if not m:
            out.append(text[pos:])
            break
        start = m.start()
        out.append(text[pos:start])
        if m.group(0) == "#":
            end = text.find("\n", start)
            end = n if end < 0 else end
            out.append(" " * (end - start))
            pos = end
            continue
        quote = m.group(1)
        i = m.end()
        if len(quote) == 3:
            end = text.find(quote, i)
            while end > 0 and text[end - 1] == "\\":
                end = text.find(quote, end + 1)
            end = n if end < 0 else end + 3
        else:
            end = i
            while end < n:
                c = text[end]
                if c == "\\":
                    end += 2
                    continue
                if c == quote or c == "\n":
                    end += c == quote
                    break
                end += 1
        out.append(_NON_NL.sub(" ", text[start:end]))
        pos = end
    return "".join(out)


def scan(text: str, lang: str = "py") -> FileScan:
    code = strip_code(text)
    src_lines = text.split("\n")
    lines = code.split("\n")
    n = len(lines)
    line_starts = [0]
    acc = 0
    for ln in lines:
        acc += len(ln) + 1
        line_starts.append(acc)
    line_starts.pop()
    indents = [len(ln) - len(ln.lstrip()) if ln.strip() else -1 for ln in lines]

    def block_end(start: int, indent: int) -> int:
        """Last line (0-based) of the block whose header is at `start`."""
        last = start
        i = start + 1
        depth = lines[start].count("(") + lines[start].count("[") - lines[start].count(")") - lines[start].count("]")
        while i < n:
            ind = indents[i]
            if depth > 0:           # still inside a multi-line signature
                depth += lines[i].count("(") + lines[i].count("[") - lines[i].count(")") - lines[i].count("]")
                last = i
            elif ind < 0:
                pass
            elif ind <= indent:
                break
            else:
                last = i
            i += 1
        # a docstring-only body is blanked by strip_code: extend over it
        j = last + 1
        while j < n and indents[j] < 0 and src_lines[j].strip() and (
                len(src_lines[j]) - len(src_lines[j].lstrip()) > indent):
            last = j
            j += 1
        return last

    symbols: list[Sym] = []
    exports: dict[str, str] = {}
    stack: list[tuple] = []   # (indent, name, kind)
    i = 0
    while i < n:
        ln = lines[i]
        m = _DEF.match(ln) if ln else None
        if m:
            indent = len(m.group("indent").expandtabs(4))
            while stack and stack[-1][0] >= indent:
                stack.pop()
            name = m.group("name")
            kw = m.group("kw")
            # only module-level definitions and class members (one level)
            inside_fn = any(k == "function" for _, _, k in stack)
            if not inside_fn and len(stack) <= 1:
                parent = stack[-1][1] if stack else ""
                end = block_end(i, indents[i])
                kind = "class" if kw == "class" else ("method" if parent else "function")
                symbols.append(Sym(name=name, kind=kind, line=_decorator_start(src_lines, i) + 1,
                                   end=end + 1, parent=parent,
                                   sig=_signature(src_lines, i), doc=_docstring(src_lines, i, end),
                                   exported=not name.startswith("_") and not parent.startswith("_")))
            stack.append((indent, name, "class" if kw == "class" else "function"))
        elif ln and ln[0] not in " \t":
            while stack:
                stack.pop()
            a = _ASSIGN.match(ln)
            if a and a.group("name") not in ("__all__",) and not a.group("name").startswith("__"):
                name = a.group("name")
                end = i
                depth = ln.count("(") + ln.count("[") + ln.count("{") - ln.count(")") - ln.count("]") - ln.count("}")
                while depth > 0 and end + 1 < n:
                    end += 1
                    l2 = lines[end]
                    depth += l2.count("(") + l2.count("[") + l2.count("{") - l2.count(")") - l2.count("]") - l2.count("}")
                if not any(s.name == name and not s.parent for s in symbols):
                    symbols.append(Sym(name=name, kind="const" if name.isupper() else "var",
                                       line=i + 1, end=end + 1, sig=src_lines[i].strip()[:160],
                                       exported=not name.startswith("_")))
        i += 1

    for s in symbols:
        if not s.parent and s.exported:
            exports[s.name] = s.name
    m = _ALL.search(text)
    if m:
        listed = set(re.findall(r"[\"']([A-Za-z_]\w*)[\"']", m.group(1)))
        if listed:
            exports = {k: v for k, v in exports.items() if k in listed}
            for name in listed:
                exports.setdefault(name, name)

    imports: list[Imp] = []
    from bisect import bisect_right

    def line_of(off):
        return bisect_right(line_starts, off)

    for m in _IMPORT.finditer(code):
        for part in m.group(1).split(","):
            bits = part.strip().split()
            if not bits:
                continue
            mod = bits[0]
            if not re.fullmatch(r"[\w.]+", mod):
                continue
            if len(bits) >= 3 and bits[1] == "as":
                imports.append(Imp(spec=mod, line=line_of(m.start()), ns=bits[2]))
            else:
                # `import a.b.c` binds the name `a`; a.b.c is still a dependency
                top = mod.split(".")[0]
                imports.append(Imp(spec=top, line=line_of(m.start()), ns=top))
                if top != mod:
                    imports.append(Imp(spec=mod, line=line_of(m.start())))
    for m in _FROM.finditer(code):
        mod = m.group(1)
        clause = m.group(2).strip("()")
        imp = Imp(spec=mod, line=line_of(m.start()), end=line_of(m.end() - 1))
        for part in clause.replace("\n", " ").split(","):
            bits = part.strip().split()
            if not bits:
                continue
            if bits[0] == "*":
                imp.star = True
                continue
            local = bits[2] if len(bits) >= 3 and bits[1] == "as" else bits[0]
            if re.fullmatch(r"\w+", bits[0]) and re.fullmatch(r"\w+", local):
                imp.names.append((bits[0], local))
        imports.append(imp)

    return FileScan(lang=lang, nlines=n, symbols=symbols, imports=imports,
                    exports=exports, code=code, line_starts=line_starts)


def _decorator_start(src_lines, i) -> int:
    j = i
    while j > 0 and src_lines[j - 1].lstrip().startswith("@"):
        j -= 1
    return j


def _signature(src_lines, i) -> str:
    parts = []
    for j in range(i, min(len(src_lines), i + 8)):
        s = src_lines[j].strip()
        parts.append(s)
        if s.endswith(":") and "".join(parts).count("(") <= "".join(parts).count(")"):
            break
    return re.sub(r"\s+", " ", " ".join(parts)).rstrip(":")[:200]


def _docstring(src_lines, i, end) -> str:
    # find the first body line after the signature
    j = i
    depth = 0
    while j <= end:
        s = src_lines[j]
        depth += s.count("(") - s.count(")")
        if depth <= 0 and s.rstrip().endswith(":"):
            break
        j += 1
    j += 1
    while j <= end and j < len(src_lines) and not src_lines[j].strip():
        j += 1
    if j >= len(src_lines):
        return ""
    s = src_lines[j].strip()
    m = re.match(r"[rRuUbB]?(\"\"\"|''')(.*)", s)
    if not m:
        return ""
    text = m.group(2)
    k = j
    while m.group(1) not in text and k + 1 < len(src_lines) and k - j < 6:
        k += 1
        nxt = src_lines[k].strip()
        if not nxt and text.strip():
            break
        text += " " + nxt
    text = text.split(m.group(1))[0].strip()
    m2 = re.search(r"(.+?[.!?])(\s|$)", text)
    return (m2.group(1) if m2 else text)[:160]
