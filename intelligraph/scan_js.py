"""Source scanner for TypeScript / JavaScript (stdlib only, no parser needed).

It is deliberately line/indent oriented: formatted code (prettier, eslint) puts
top-level declarations at column 0 and class members one indent deeper, which
is all we need to find declarations, their line ranges, imports and exports.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from dataclasses import dataclass, field

IDENT = r"[A-Za-z_$][\w$]*"

_TOKEN_START = re.compile(r"//|/\*|[\"'`/]")
# a regular-expression literal: body up to the closing slash on the same line, then flags
_REGEX_BODY = re.compile(r"/(?![*/])(?:\\.|\[(?:\\.|[^\]\\\n])*\]|[^/\\\n\[])+/[A-Za-z]*")
# a slash starts a regex (not a division) after one of these, or after `=>` or these keywords
_REGEX_AFTER = frozenset("(,=:[!&|?{;")
_REGEX_AFTER_WORD = re.compile(r"(?:^|[^\w$.])(?:return|typeof|case|in|of|delete|void|throw|new|else|do|yield|await)$")
_DQ_END = re.compile(r'(?:\\.|[^"\\\n])*"?')
_SQ_END = re.compile(r"(?:\\.|[^'\\\n])*'?")
_NON_NL = re.compile(r"[^\n]")


def strip_code(text: str, keep_strings: bool = False) -> str:
    """Blank out comments and string contents, keeping length and newlines.
    With `keep_strings`, only comments are blanked (quoted strings survive).

    The result is safe to scan for identifiers and brackets: nothing inside a
    comment or a string literal survives. `${...}` parts of template literals
    are kept as code.
    """
    out = []
    pos = 0
    n = len(text)
    find = _TOKEN_START.search
    while True:
        m = find(text, pos)
        if not m:
            out.append(text[pos:])
            break
        start = m.start()
        out.append(text[pos:start])
        tok = m.group(0)
        if tok == "//":
            end = text.find("\n", start)
            if end < 0:
                end = n
            out.append(" " * (end - start))
            pos = end
        elif tok == "/*":
            end = text.find("*/", start + 2)
            end = n if end < 0 else end + 2
            out.append(_NON_NL.sub(" ", text[start:end]))
            pos = end
        elif tok == '"':
            end = _DQ_END.match(text, start + 1).end()
            out.append(text[start:end] if keep_strings else " " * (end - start))
            pos = end
        elif tok == "'":
            end = _SQ_END.match(text, start + 1).end()
            out.append(text[start:end] if keep_strings else " " * (end - start))
            pos = end
        elif tok == "/":
            # division, or a regex literal whose quotes and backticks must not open a string
            m2 = _REGEX_BODY.match(text, start) if _regex_can_start(text, start) else None
            if m2:
                out.append(text[start:m2.end()] if keep_strings else " " * (m2.end() - start))
                pos = m2.end()
            else:
                out.append("/")
                pos = start + 1
        else:  # template literal
            pos = _strip_template(text, start, out)
    return "".join(out)


def _regex_can_start(text: str, at: int) -> bool:
    j = at - 1
    while j >= 0 and text[j] in " \t\r\n":
        j -= 1
    if j < 0:
        return True
    c = text[j]
    if c in _REGEX_AFTER:
        return True
    if c == ">":
        return j > 0 and text[j - 1] == "="          # `=> /re/`, not JSX text or a comparison
    if c.isalpha():
        return bool(_REGEX_AFTER_WORD.search(text, max(0, j - 12), j + 1))
    return False


def _strip_template(text: str, start: int, out: list) -> int:
    """Blank a template literal starting at `start`; keep `${code}` parts."""
    n = len(text)
    i = start + 1
    seg = start
    while i < n:
        c = text[i]
        if c == "\\":
            i += 2
            continue
        if c == "`":
            out.append(_NON_NL.sub(" ", text[seg:i + 1]))
            return i + 1
        if c == "$" and i + 1 < n and text[i + 1] == "{":
            out.append(_NON_NL.sub(" ", text[seg:i + 2]))
            # copy code until the matching brace
            depth = 1
            j = i + 2
            code_start = j
            while j < n and depth:
                cj = text[j]
                if cj == "{":
                    depth += 1
                elif cj == "}":
                    depth -= 1
                elif cj == "`":
                    out.append(text[code_start:j])
                    j = _strip_template(text, j, out)
                    code_start = j
                    continue
                elif cj in "\"'":
                    endm = (_DQ_END if cj == '"' else _SQ_END).match(text, j + 1).end()
                    out.append(text[code_start:j])
                    out.append(" " * (endm - j))
                    j = endm
                    code_start = j
                    continue
                j += 1
            out.append(text[code_start:max(code_start, j - 1)])
            out.append(" ")  # the closing brace
            i = j
            seg = j
            continue
        i += 1
    out.append(_NON_NL.sub(" ", text[seg:n]))
    return n


@dataclass
class Sym:
    name: str
    kind: str           # function class interface type enum const method prop member
    line: int           # 1-based
    end: int
    parent: str = ""
    sig: str = ""
    doc: str = ""
    exported: bool = False


@dataclass
class Imp:
    spec: str
    line: int
    names: list = field(default_factory=list)   # [(imported_name, local_name)]
    default: str = ""                           # local name of default import
    ns: str = ""                                # local name of `* as ns`
    reexport: bool = False                      # `export ... from`
    star: bool = False                          # `export * from`
    type_only: bool = False
    end: int = 0                                # last line of the statement


@dataclass
class FileScan:
    lang: str
    nlines: int
    symbols: list
    imports: list
    exports: dict        # exported name -> local name ("default" key for default export)
    code: str            # stripped text, same offsets as the source
    line_starts: list

    def line_of(self, offset: int) -> int:
        return bisect_right(self.line_starts, offset)


_DECL = re.compile(
    r"^(?P<export>export\s+)?(?P<default>default\s+)?(?:declare\s+)?(?:abstract\s+)?(?P<async>async\s+)?"
    r"(?P<kw>function(?:\s*\*)?|class|interface|type|const\s+enum|enum|namespace|module|const|let|var)"
    r"(?:\s+(?P<name>" + IDENT + r"))?"
)
_EXPORT_DEFAULT_EXPR = re.compile(r"^export\s+default\s+(?:new\s+)?(?:[\w$.]+\()*\s*(" + IDENT + r")")
_EXPORT_LIST = re.compile(r"export\s+(type\s+)?\{([^}]*)\}\s*(?:from\s*(['\"])([^'\"]+)\3)?")
_EXPORT_STAR = re.compile(r"export\s+(?:type\s+)?\*\s*(?:as\s+(" + IDENT + r")\s+)?from\s*(['\"])([^'\"]+)\2")
_IMPORT_FROM = re.compile(r"import\s+(type\s+)?([^;'\"]*?)\s*from\s*(['\"])([^'\"]+)\3")
_IMPORT_BARE = re.compile(r"import\s*(['\"])([^'\"]+)\1")
_REQUIRE = re.compile(
    r"(?:(?:const|let|var)\s+(\{[^}]*\}|" + IDENT + r")\s*=\s*)?(?:require|import)\(\s*(['\"])([^'\"]+)\2\s*\)"
)
_CJS_EXPORT = re.compile(r"^(?:module\.)?exports\.(" + IDENT + r")\s*=", re.M)
_CJS_EXPORT_OBJ = re.compile(r"^module\.exports\s*=\s*\{([^}]*)\}", re.M)
_ARROW_FN = re.compile(
    r"=\s*(?:async\s*)?(?:<[^()]*>\s*)?(?:\([^)]*\)|\(|" + IDENT + r")\s*(?::[^=]*)?=>"
    r"|=\s*(?:async\s*)?(?:<[^()]*>\s*)?\(\s*$"
    r"|=\s*(?:async\s+)?function\b"
    r"|=\s*[\w$.]+(?:<[^>]*>)?\(\s*(?:async\s*)?(?:function\b|\(|" + IDENT + r"\s*=>)"
)
_MEMBER = re.compile(
    r"^(?:(?:public|private|protected|static|readonly|abstract|async|override|declare|get|set|accessor)\s+)*"
    r"(?P<star>\*\s*)?(?P<hash>#)?(?P<name>" + IDENT + r")\s*(?P<opt>[?!])?\s*(?P<rest>[(<:=;,]|$)"
)
_DECORATOR_NAME = re.compile(r"@[\w$.]+\s*")


def _after_decorators(ln: str) -> str:
    """`@Input() title = ""` -> `title = ""`: what follows the decorators written on the same line.
    "" when the line is decorators only, or a decorator's arguments run on to the next line."""
    while ln.startswith("@"):
        m = _DECORATOR_NAME.match(ln)
        if not m:
            return ""
        i = m.end()
        if i < len(ln) and ln[i] == "(":
            depth = 0
            while i < len(ln):
                if ln[i] == "(":
                    depth += 1
                elif ln[i] == ")":
                    depth -= 1
                    if depth == 0:
                        break
                i += 1
            if depth:
                return ""
            i += 1
        ln = ln[i:].lstrip()
    return ln


_NOT_MEMBER = frozenset(
    "if for while switch return catch else do try throw new typeof await yield case default break "
    "continue function const let var import export super this delete void in of".split()
)
_KEYWORD_METHODS = frozenset("catch delete default import export do try in of void new continue break typeof".split())
_CONT_END = tuple("=([{,+-*/|&?:<.")
_CONT_START = ("|", "&", ".", "?", ":", "+", "*", "/", "=", ")", "]", ">", "extends", "implements", "{", "=>", ",")

LANG_BY_EXT = {
    ".ts": "ts", ".tsx": "tsx", ".mts": "ts", ".cts": "ts",
    ".js": "js", ".jsx": "jsx", ".mjs": "js", ".cjs": "js",
}


def scan(text: str, lang: str = "ts") -> FileScan:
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

    # bracket depth at the end of every line (may drift on odd JSX text; only
    # used relative to a declaration's own start line)
    depth_end = [0] * n
    d = 0
    for i, ln in enumerate(lines):
        if ln:
            d += (ln.count("{") + ln.count("(") + ln.count("[")
                  - ln.count("}") - ln.count(")") - ln.count("]"))
        depth_end[i] = d

    indents = [len(ln) - len(ln.lstrip()) if ln.strip() else -1 for ln in lines]

    def next_code_line(i: int) -> int:
        j = i + 1
        while j < n and indents[j] < 0:
            j += 1
        return j

    def find_end(start: int, limit: int) -> int:
        """Last line (0-based) of the statement that begins at `start`."""
        base = depth_end[start - 1] if start > 0 else 0
        i = start
        while i < limit:
            if indents[i] < 0 and i > start:
                i += 1
                continue
            if depth_end[i] <= base:
                tail = lines[i].rstrip()
                if tail.endswith("=>"):
                    pass
                elif not tail.endswith(_CONT_END) or tail.endswith(("++", "--")):
                    j = next_code_line(i)
                    if j >= limit or not lines[j].lstrip().startswith(_CONT_START):
                        return i
                elif tail.endswith("{") or tail.endswith("(") or tail.endswith("["):
                    pass
            i += 1
        # ran into the next declaration: back up over blank lines
        i = limit - 1
        while i > start and indents[i] < 0:
            i -= 1
        return i

    symbols: list[Sym] = []
    exports: dict[str, str] = {}
    top: list[tuple] = []      # (line_idx, match)
    for i, ln in enumerate(lines):
        if not ln or ln[0] in " \t})]":
            continue
        m = _DECL.match(ln)
        if m:
            top.append((i, m))
            continue
        if ln.startswith("export default"):
            m2 = _EXPORT_DEFAULT_EXPR.match(ln)
            if m2 and m2.group(1) not in ("function", "class", "async", "new"):
                exports["default"] = m2.group(1)

    top_lines = [i for i, _ in top] + [n]
    for idx, (i, m) in enumerate(top):
        kw = " ".join(m.group("kw").split()).rstrip("*").strip()
        name = m.group("name")
        is_default = bool(m.group("default"))
        if not name:
            if not is_default:
                continue
            name = "default"
        if kw in ("const", "let", "var") and not name:
            continue
        limit = top_lines[idx + 1]
        end = find_end(i, limit)
        header = " ".join(l.strip() for l in src_lines[i:min(end, i + 5) + 1])
        if kw == "function":
            kind = "function"
        elif kw in ("const", "let", "var"):
            code_header = " ".join(l.strip() for l in lines[i:min(end, i + 5) + 1])
            is_fn = _ARROW_FN.search(code_header) or _ARROW_FN.search(lines[i].rstrip())
            kind = "function" if is_fn else ("const" if kw == "const" else "var")
        elif kw == "const enum":
            kind = "enum"
        elif kw == "module":
            kind = "namespace"
        else:
            kind = kw
        exported = bool(m.group("export"))
        sym = Sym(name=name, kind=kind, line=i + 1, end=end + 1, exported=exported,
                  sig=_signature(src_lines, lines, i, end), doc=_doc_above(src_lines, i))
        symbols.append(sym)
        if exported:
            exports["default" if is_default else name] = name
        if kind in ("class", "interface", "enum", "namespace") or (
            kind in ("type", "const") and end > i
        ):
            _scan_members(sym, lines, src_lines, indents, i, end, depth_end, symbols)

    symbols = _merge_overloads(symbols)
    # import/export clauses are parsed from comment-free text (a `{@link x}` in a
    # doc comment inside an export list must not end the list)
    has_comments = "//" in text or "/*" in text
    imports = _scan_imports(strip_code(text, keep_strings=True) if has_comments else text, code, line_starts, exports)
    for m in _CJS_EXPORT.finditer(code):
        exports.setdefault(m.group(1), m.group(1))
    for m in _CJS_EXPORT_OBJ.finditer(code):
        for part in m.group(1).split(","):
            nm = part.split(":")[0].strip()
            if re.fullmatch(IDENT, nm or ""):
                exports.setdefault(nm, nm)

    return FileScan(lang=lang, nlines=n, symbols=symbols, imports=imports,
                    exports=exports, code=code, line_starts=line_starts)


def _signature(src_lines, lines, start, end) -> str:
    """The declaration header as written, joined to one line, body cut off."""
    parts = []
    for i in range(start, min(end, start + 6) + 1):
        code_ln = lines[i]
        src_ln = src_lines[i] if i < len(src_lines) else ""
        cut = -1
        # stop at the opening brace of the body or at the arrow
        for marker in ("=>", "{"):
            p = code_ln.find(marker)
            if p >= 0 and (cut < 0 or p < cut):
                # `{` that opens an object type inside params is not the body:
                # only cut when the bracket depth of the header is balanced
                head = "".join(lines[start:i]) + code_ln[:p]
                if head.count("(") <= head.count(")"):
                    cut = p + (2 if marker == "=>" else 0)
        if cut >= 0:
            parts.append(src_ln[:cut].strip())
            break
        parts.append(src_ln.strip())
    sig = " ".join(p for p in parts if p)
    sig = re.sub(r"\s+", " ", sig).rstrip("{").rstrip()
    return sig[:200]


def _doc_above(src_lines, start) -> str:
    """First sentence of the comment block right above a declaration."""
    i = start - 1
    # skip decorators
    while i >= 0 and src_lines[i].lstrip().startswith("@"):
        i -= 1
    if i < 0:
        return ""
    ln = src_lines[i].strip()
    collected = []
    if ln.endswith("*/"):
        while i >= 0:
            collected.append(src_lines[i])
            if "/*" in src_lines[i]:
                break
            i -= 1
        collected.reverse()
    elif ln.startswith("//"):
        while i >= 0 and src_lines[i].strip().startswith("//"):
            collected.append(src_lines[i])
            i -= 1
        collected.reverse()
    else:
        return ""
    words = []
    for c in collected:
        c = c.strip()
        c = re.sub(r"^/\*+|\*+/$|^\*+\s?|^//+\s?", "", c).strip()
        if c.startswith("@"):
            break
        if c:
            words.append(c)
        elif words:
            break
    doc = " ".join(words)
    if re.match(r"(eslint|prettier|ts-|@ts-|istanbul|c8 |biome)", doc):
        return ""
    m = re.search(r"(.+?[.!?])(\s|$)", doc)
    return (m.group(1) if m else doc)[:160]


def _scan_members(parent: Sym, lines, src_lines, indents, start, end, depth_end, out: list):
    """Members of a class / interface / enum / object literal, by indentation."""
    # the body opens on the first header line that ends with "{" — this skips
    # multi-line generic parameter lists and heritage clauses
    body = -1
    typed = parent.kind in ("class", "interface")
    angle = paren = 0
    for i in range(start, min(end, start + (40 if typed else 12)) + 1):
        ln = lines[i].replace("=>", "")
        angle += ln.count("<") - ln.count(">")
        paren += ln.count("(") - ln.count(")")
        # `extends Base<\n  {` opens an object type inside the type arguments, not the body
        if lines[i].rstrip().endswith("{") and not (typed and (angle > 0 or paren > 0)):
            body = i
            break
    if body < 0:
        return
    if parent.kind == "const" and not (parent.exported or parent.name.isupper()):
        return
    member_indent = -1
    for i in range(body + 1, end + 1):
        if indents[i] >= 0:
            member_indent = indents[i]
            break
    if member_indent <= (indents[start] if indents[start] >= 0 else 0):
        return
    is_enum = parent.kind == "enum"
    is_data = parent.kind in ("interface", "type", "const")
    count = 0
    member_lines = [i for i in range(body + 1, end)
                    if indents[i] == member_indent and lines[i].lstrip()[0] not in "})]"]
    member_lines.append(end)
    for k, i in enumerate(member_lines[:-1]):
        ln = lines[i].strip()
        if ln.startswith("@"):          # Angular: `@Input() title = ""`, `@HostListener("click") onClick() {`
            ln = _after_decorators(ln)
        if not ln or ln[0] in "})]@.?:|&":
            continue
        m = _MEMBER.match(ln)
        if not m:
            continue
        name = m.group("name")
        rest = m.group("rest")
        if name in _NOT_MEMBER:
            # `catch(...)`, `delete(...)` are legal method names; statements
            # cannot sit directly in a class or interface body
            if not (name in _KEYWORD_METHODS and rest in ("(", "<") and parent.kind in ("class", "interface")):
                continue
        nxt = member_lines[k + 1]
        j = nxt - 1 if nxt > i else i
        while j > i and (indents[j] < 0 or lines[j].strip().startswith("@")):
            j -= 1
        if is_enum:
            kind = "member"
        elif rest in ("(", "<"):
            kind = "method"
        elif rest in ("=", ":") and parent.kind == "class" and (
                _ARROW_FN.search(ln) or (j > i and _ARROW_FN.search(" ".join(x.strip() for x in lines[i:min(j, i + 8) + 1])))):
            kind = "method"
        elif rest == "=" and _ARROW_FN.search(ln):
            kind = "method"
        else:
            kind = "prop" if not (parent.kind == "const") else "member"
            if parent.kind == "class" and rest not in (":", "=", ";", ""):
                continue
        if parent.kind == "const" and rest not in (":", "(", ",", ""):
            continue
        if kind in ("member", "prop") and j > i and depth_end[i] <= (depth_end[i - 1] if i else 0):
            j = i
        out.append(Sym(name=name, kind=kind, line=i + 1, end=j + 1, parent=parent.name,
                       sig=re.sub(r"\s+", " ", src_lines[i].strip()).rstrip("{").rstrip()[:160],
                       doc=_doc_above(src_lines, i) if kind == "method" else "",
                       exported=parent.exported))
        count += 1
        if count >= 400 or (is_data and count >= 250):
            break


def _merge_overloads(symbols: list) -> list:
    """TypeScript overload signatures followed by the implementation are one
    symbol: keep the first declaration and extend it to the last."""
    out: list = []
    last: dict = {}
    for s in symbols:
        key = (s.parent, s.name)
        prev = last.get(key)
        if prev is not None and s.kind == prev.kind and s.kind in ("function", "method") and s.line - prev.end <= 12:
            prev.end = max(prev.end, s.end)
            prev.exported = prev.exported or s.exported
            continue
        last[key] = s
        out.append(s)
    return out


def _parse_names(clause: str) -> list:
    names = []
    for part in clause.split(","):
        part = part.strip()
        if not part:
            continue
        part = re.sub(r"^type\s+", "", part)
        bits = re.split(r"\s+as\s+", part)
        a = bits[0].strip()
        b = bits[-1].strip()
        if re.fullmatch(IDENT, a) and re.fullmatch(IDENT, b):
            names.append((a, b))
    return names


def _scan_imports(text: str, code: str, line_starts: list, exports: dict) -> list:
    imports: list[Imp] = []

    def line_of(off):
        return bisect_right(line_starts, off)

    def live(m, kw):
        # the keyword must have survived stripping (i.e. not in a comment/string)
        return code.startswith(kw, m.start())

    for m in _IMPORT_FROM.finditer(text):
        if not live(m, "import"):
            continue
        clause = m.group(2).strip()
        imp = Imp(spec=m.group(4), line=line_of(m.start()), type_only=bool(m.group(1)), end=line_of(m.end() - 1))
        brace = re.search(r"\{([^}]*)\}", clause, re.S)
        if brace:
            imp.names = _parse_names(brace.group(1))
            clause = clause[:brace.start()] + clause[brace.end():]
        ns = re.search(r"\*\s*as\s+(" + IDENT + ")", clause)
        if ns:
            imp.ns = ns.group(1)
            clause = clause[:ns.start()] + clause[ns.end():]
        dflt = re.match(r"\s*(" + IDENT + ")", clause)
        if dflt:
            imp.default = dflt.group(1)
        imports.append(imp)
    for m in _IMPORT_BARE.finditer(text):
        if live(m, "import"):
            imports.append(Imp(spec=m.group(2), line=line_of(m.start())))
    for m in _EXPORT_STAR.finditer(text):
        if not live(m, "export"):
            continue
        imp = Imp(spec=m.group(3), line=line_of(m.start()), reexport=True, end=line_of(m.end() - 1))
        if m.group(1):
            imp.ns = m.group(1)
            exports[m.group(1)] = m.group(1)
        else:
            imp.star = True
        imports.append(imp)
    for m in _EXPORT_LIST.finditer(text):
        if not live(m, "export"):
            continue
        names = _parse_names(m.group(2))
        if m.group(4):
            imports.append(Imp(spec=m.group(4), line=line_of(m.start()), names=names,
                               reexport=True, type_only=bool(m.group(1)), end=line_of(m.end() - 1)))
        else:
            for local, exported in names:
                exports[exported] = local
    for m in _REQUIRE.finditer(text):
        kw_pos = code.find("require", m.start(), m.end())
        if kw_pos < 0:
            kw_pos = code.find("import", m.start(), m.end())
            if kw_pos < 0:
                continue
        imp = Imp(spec=m.group(3), line=line_of(m.start()))
        target = m.group(1)
        if target:
            if target.startswith("{"):
                imp.names = [(a, b) for a, b in (
                    (p.split(":")[0].strip(), p.split(":")[-1].strip())
                    for p in target.strip("{}").split(",") if p.strip())
                    if re.fullmatch(IDENT, a) and re.fullmatch(IDENT, b)]
            else:
                imp.default = target
                imp.ns = target
        imports.append(imp)
    return imports
