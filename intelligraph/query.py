"""Query engine: find / show / usages / map / trace over one or more indexes.

Every public method returns plain text that is already token-budgeted. The
formats are deliberately terse and regular: `path:start-end` locations that a
Read tool accepts, one fact per line, and at most one next-step hint.
"""

from __future__ import annotations

import difflib
import json
import math
import os
import re
import time
from collections import OrderedDict, defaultdict

from . import scan_js, scan_py
from . import areas as areas_mod
from .index import ROLE_SIDE, ROLE_SOURCE, ROLE_TEST, Index, lang_of, read_text, scan_text
from .textutil import SYNONYMS, clip, est_tokens, identifiers_in, norm_path, query_terms, split_identifier, stem

KIND_WEIGHT = {
    "class": 1.0, "function": 1.0, "interface": 1.0, "type": 1.0, "enum": 1.0, "namespace": 0.9,
    "const": 0.9, "var": 0.8, "method": 0.85, "prop": 0.55, "member": 0.6, "section": 0.5,
}
ROLE_WEIGHT = {ROLE_SOURCE: 1.0, ROLE_SIDE: 0.6, ROLE_TEST: 0.45}
CALLABLE = ("function", "method", "class")

# Member names that exist on JavaScript/DOM/Node/Python built-ins or are generic enough that an
# access `x.name` says nothing about the type of `x`. For a method with one of these names only
# receivers that can be tied to its class are reported (see Engine._member_by_name).
BUILTIN_MEMBERS = frozenset("""
then catch finally all allSettled race any resolve reject get set has add delete clear keys values entries forEach
map filter find findIndex findLast findLastIndex some every reduce reduceRight includes indexOf lastIndexOf push pop
shift unshift slice splice concat join sort reverse flat flatMap fill at with length size toString valueOf toJSON
toSorted toReversed copyWithin normalize trim trimStart trimEnd split replace replaceAll match matchAll search test
exec startsWith endsWith padStart padEnd repeat charAt charCodeAt codePointAt substring substr toLowerCase
toUpperCase localeCompare call apply bind next return throw hasOwnProperty isPrototypeOf toFixed toPrecision
toISOString toLocaleString toLocaleDateString getFullYear getMonth getDate getHours getMinutes getSeconds
on off once emit addEventListener removeEventListener dispatchEvent addListener removeListener
removeAllListeners append appendChild prepend insertBefore replaceChild cloneNode remove removeChild contains closest
matches querySelector querySelectorAll getElementById getElementsByClassName createElement createTextNode
getAttribute setAttribute removeAttribute getBoundingClientRect scrollTo scrollBy scrollIntoView focus blur click
select submit preventDefault stopPropagation stopImmediatePropagation observe unobserve disconnect connect
postMessage terminate play pause load show hide toggle item getItem setItem removeItem getContext toDataURL toBlob
save restore translate rotate scale transform setTransform resetTransform beginPath closePath moveTo lineTo
bezierCurveTo quadraticCurveTo arc arcTo ellipse rect roundRect stroke clip fillRect strokeRect clearRect fillText
strokeText measureText drawImage createLinearGradient createRadialGradient createPattern getImageData putImageData
setLineDash getLineDash isPointInPath
close open send write read end abort signal destroy resume listen kill exit ref unref flush cancel
parse stringify assign freeze create from of is clone equals min max abs floor ceil round
arrayBuffer blob formData redirect getAll
name message stack type value key id data status headers body json text url ok current props state children style
target width height x y top left right bottom default path source label title options config context parent node
log warn error info debug now getTime update items copy extend insert index
count format encode decode strip lower upper isdigit startswith endswith render init start stop reset run execute
subscribe unsubscribe complete pipe dispose mount unmount enable disable register validate handle process
""".split())

_SNAP_RE = re.compile(r"^snapshot://([^/\s]+)/?")


def _unsnap(target: str, repo):
    """`snapshot://name/path` (how files of a downloaded snapshot are shown)
    -> (`path`, `name`)."""
    m = _SNAP_RE.match(target or "")
    if m:
        return target[m.end():], m.group(1)
    return target, repo


_LOC_RE = re.compile(r"^(?P<path>[^:#]+?)(?::(?P<a>\d+)(?:-(?P<b>\d+))?)?$")
_ALIAS_TMPL = (
    r"=\s*(?:readonly\s+)?(?:keyof\s+)?\(?\s*(?:typeof\s+)?{n}\b\s*\)?(?:\s*\[[^\]]*\])*\s*;?\s*$"
    r"|=\s*[A-Za-z]+<\s*(?:keyof\s+)?(?:typeof\s+)?{n}\b[^=]*>\s*(?:\[[^\]]*\])*\s*;?\s*$"
)


class Hit:
    __slots__ = ("idx", "row", "score", "why")

    def __init__(self, idx, row, score, why=""):
        self.idx, self.row, self.score, self.why = idx, row, score, why

    @property
    def qname(self):
        return self.row["qname"]


class Engine:
    def __init__(self, indexes: list[Index], primary: Index | None = None, abs_paths: bool = False):
        self.indexes = indexes
        self.primary = primary or (indexes[0] if indexes else None)
        self.abs_paths = abs_paths
        self._occ_cache: OrderedDict = OrderedDict()
        self._rel_roots: dict = {}
        # set when a lookup found nothing by name: the caller may re-scan for new files and retry
        self.missed = False

    # ── helpers ────────────────────────────────────────────────────
    def _select(self, repo: str | None) -> list[Index]:
        if not repo:
            return self.indexes
        want = repo.lower()
        hits = [i for i in self.indexes if i.name.lower() == want]
        return hits or [i for i in self.indexes if want in i.name.lower()] or self.indexes

    def path(self, idx: Index, rel: str) -> str:
        """How a file is shown to the agent: relative for the repository the
        agent works in, absolute for the others (so Read works either way)."""
        if self.abs_paths or self.primary is None:
            return f"{idx.root}/{rel}"
        if idx is self.primary:
            return rel
        prefix = self._rel_roots.get(idx.db_path)
        if prefix is None:
            try:
                up = norm_path(os.path.relpath(idx.root, self.primary.root))
            except ValueError:            # different drive on Windows
                up = idx.root
            prefix = up if (up.count("../") <= 3 and len(up) < len(idx.root)) else idx.root
            self._rel_roots[idx.db_path] = prefix
        return f"{prefix}/{rel}" if rel else prefix

    def loc(self, idx: Index, rel: str, a: int = 0, b: int = 0) -> str:
        p = self.path(idx, rel)
        if a and b and b > a:
            return f"{p}:{a}-{b}"
        return f"{p}:{a}" if a else p

    def _repo_tag(self, idx: Index) -> str:
        return f" [{idx.name}]" if len(self.indexes) > 1 and idx is not self.primary else ""

    def _file(self, idx: Index, fid: int):
        return idx.conn().execute("SELECT * FROM files WHERE id=?", (fid,)).fetchone()

    def _status_note(self) -> str:
        notes = []
        for idx in self.indexes:
            st = idx.build_state
            if st["phase"] not in ("idle",):
                pct = f" {st['done']}/{st['total']}" if st["total"] else ""
                notes.append(f"{idx.name}: indexing ({st['phase']}{pct})")
            elif st.get("error"):
                notes.append(f"{idx.name}: index error: {st['error']}")
        return ("note: " + "; ".join(notes) + " — results may be incomplete.\n") if notes else ""

    # ── symbol lookup / ranking ────────────────────────────────────
    def _search(self, query: str, repo: str | None = None, kind: str | None = None,
                limit: int = 30, exact_only: bool = False) -> list[Hit]:
        q = query.strip().strip("`'\"")
        q = re.sub(r"\(\)$", "", q)
        hits: dict = {}

        def add(idx, row, score, why):
            if kind and row["kind"] != kind and not (kind == "function" and row["kind"] == "method"):
                return
            key = (id(idx), row["id"])
            role = row["role"]
            score *= ROLE_WEIGHT.get(role, 1.0) * KIND_WEIGHT.get(row["kind"], 0.8)
            if row["exported"]:
                score *= 1.1
            if row["layer"] != "scan":
                score *= 0.9
            score += min(12.0, 3.0 * math.log2(1 + (row["nfiles"] or 0)))
            if idx is self.primary:
                score += 0.5
            prev = hits.get(key)
            if prev is None or prev.score < score:
                hits[key] = Hit(idx, row, score, why)

        base_sql = ("SELECT s.*, f.path AS path, f.role AS role, f.lang AS lang FROM symbols s"
                    " JOIN files f ON f.id = s.file_id WHERE ")
        is_ident = re.fullmatch(r"[A-Za-z_$#][\w$]*(?:\.[A-Za-z_$#][\w$]*)*", q) is not None
        for idx in self._select(repo):
            c = idx.conn()
            if is_ident:
                last = q.split(".")[-1]
                parent = q.rsplit(".", 1)[0].split(".")[-1] if "." in q else ""
                for row in c.execute(base_sql + "s.lname = ? LIMIT 200", (last.lower(),)):
                    if parent and row["parent"].lower() != parent.lower():
                        # `module.func` style: accept when the parent names the file
                        if parent.lower() not in row["path"].lower():
                            continue
                        add(idx, row, 80 + (10 if row["name"] == last else 0), "name")
                        continue
                    score = 100 + (10 if row["name"] == last else 0) + (15 if parent else 0)
                    if not parent and row["parent"]:
                        score -= 12
                    add(idx, row, score, "exact")
            if exact_only:
                continue
            if is_ident and "." not in q and len(q) >= 3:
                ql = q.lower()
                esc = ql.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
                for row in c.execute(base_sql + "s.lname LIKE ? ESCAPE '\\' AND s.lname != ? LIMIT 60",
                                     (esc + "%", ql)):
                    add(idx, row, 30 + 25 * len(ql) / max(len(row["lname"]), 1), "prefix")
                if len(hits) < limit:
                    for row in c.execute(base_sql + "s.lname LIKE ? ESCAPE '\\' AND s.lname NOT LIKE ? ESCAPE '\\' LIMIT 60",
                                         ("%" + esc + "%", esc + "%")):
                        add(idx, row, 18 + 20 * len(ql) / max(len(row["lname"]), 1), "contains")
            terms = query_terms(q)
            if not terms:
                continue
            nsyms = max(1, c.execute("SELECT COUNT(*) FROM symbols").fetchone()[0])
            acc: dict[int, dict] = defaultdict(dict)
            for t in terms:
                rows = c.execute("SELECT sym_id, w FROM terms WHERE term = ? LIMIT 20000", (t,)).fetchall()
                partial = False
                if len(rows) < 3 and len(t) >= 4:
                    rows = c.execute("SELECT sym_id, w FROM terms WHERE term >= ? AND term < ? LIMIT 5000",
                                     (t, t + "\uffff")).fetchall()
                    partial = True
                batches = [(rows, 0.6 if partial else 1.0)] if rows else []
                for other in SYNONYMS.get(t, ()):       # "tiny" also finds code that says "small"
                    more = c.execute("SELECT sym_id, w FROM terms WHERE term = ? LIMIT 20000", (other,)).fetchall()
                    if more:
                        batches.append((more, 0.7))
                for rows, weight in batches:
                    idf = math.log(1 + nsyms / len(rows))
                    for r in rows:
                        w = r["w"] * idf * weight
                        d = acc[r["sym_id"]]
                        if d.get(t, 0) < w:
                            d[t] = w
            if not acc:
                continue
            scored = []
            for sid, d in acc.items():
                cov = len(d) / len(terms)
                scored.append((sum(d.values()) * (cov ** 1.5), sid, len(d)))
            scored.sort(reverse=True)
            top = scored[: max(limit * 4, 60)]
            best = top[0][0] if top else 1.0
            ids = [sid for _, sid, _ in top]
            rows = {}
            for chunk_start in range(0, len(ids), 400):
                chunk = ids[chunk_start:chunk_start + 400]
                for row in c.execute(base_sql + f"s.id IN ({','.join('?' * len(chunk))})", chunk):
                    rows[row["id"]] = row
            qset = set(terms)
            for sc, sid, nmatch in top:
                row = rows.get(sid)
                if row is None:
                    continue
                name_terms = {stem(p) for p in split_identifier(row["name"])}
                bonus = 1.0
                if name_terms and name_terms <= qset:
                    bonus = 1.35           # every word of the name is in the query
                if qset <= name_terms:
                    bonus *= 1.15          # the name contains every query word
                add(idx, row, 55.0 * (sc / best) * bonus * (0.55 + 0.45 * nmatch / len(terms)), "words")
        # a symbol with exactly the name asked for outranks any fuzzier match, wherever it lives
        out = sorted(hits.values(), key=lambda h: (h.why != "exact", -h.score))
        return out[:limit]

    def _resolve_symbol(self, target: str, repo: str | None = None):
        """Best symbol for a name; returns (hit, alternates)."""
        t = target.strip().strip("`'\"")
        # `path#Name` / `path::Name`
        m = re.match(r"^(.*?)(?:#|::)([\w$.]+)$", t)
        path_filter = ""
        if m and ("/" in m.group(1) or "." in m.group(1)):
            path_filter, t = norm_path(m.group(1)), m.group(2)
        hits = self._search(t, repo=repo, exact_only=True)
        if not hits and not path_filter:
            named = self._by_selector(t, repo)
            if named:
                path_filter, t = named
                hits = self._search(t, repo=repo, exact_only=True)
        if path_filter:
            pf = path_filter.lower()
            hits = [h for h in hits if pf in h.row["path"].lower() or h.row["path"].lower() in pf] or hits
        if not hits:
            self.missed = True
            return None, []
        top = hits[0]
        alts = [h for h in hits[1:] if h.row["name"] == top.row["name"] and h.row["parent"] == top.row["parent"]][:6]
        return top, alts

    def _by_selector(self, text: str, repo: str | None = None):
        """What a template calls a component, directive or pipe (`<app-card>`, `[appTip]`, `money`):
        (path, class name) of its declaration, when a source recorded the name."""
        sel = text.strip().strip("<>/[]() ")
        if not sel or len(sel) > 80 or " " in sel:
            return None
        for idx in self._select(repo):
            rows = idx.conn().execute("SELECT text FROM notes WHERE kind='selector' AND key=? LIMIT 3", (sel,)).fetchall()
            if len(rows) == 1:               # two declarations of one selector: no telling which is meant
                path, _, cls = rows[0]["text"].partition("\t")
                return path, cls
        return None

    def _refresh(self, idx: Index, rels):
        try:
            idx.refresh_paths(list(rels))
        except Exception:
            pass

    # ── find ───────────────────────────────────────────────────────
    def find(self, query: str, repo: str | None = None, kind: str | None = None, limit: int = 8) -> str:
        query = (query or "").strip()
        if not query:
            return "find: give a symbol name, a file name, or a few words."
        limit = max(1, min(int(limit or 8), 20))
        note = self._status_note()
        named = self._by_selector(query, repo)
        if named and not self._search(query, repo=repo, exact_only=True):
            note += f"{query} is the template name of {named[1]} ({named[0]})\n"
            query = named[1]
        file_hits = self._find_files(query, repo)
        hits = self._search(query, repo=repo, kind=kind, limit=limit + 12)
        if hits:
            by_idx = defaultdict(set)
            for h in hits[:limit]:
                by_idx[h.idx].add(h.row["path"])
            refreshed = sum(idx.refresh_paths(list(p)) or 0 for idx, p in by_idx.items())
            if refreshed:
                hits = self._search(query, repo=repo, kind=kind, limit=limit + 12)
        if not any(h.why == "exact" for h in hits):
            self.missed = True
        if re.fullmatch(r"[A-Za-z_$][\w$]*", query) and not any(h.why == "exact" for h in hits):
            ext = self._external(query, repo)
            if ext:
                out = [self._show_external(ext, 14)]
                if hits:
                    out.append("similar names in this project: " + "; ".join(
                        f"{h.qname} {self.loc(h.idx, h.row['path'], h.row['line'])}" for h in hits[:3]))
                return note + "\n".join(out)
        lines = []
        if file_hits and (not hits or _looks_like_path(query) or hits[0].score < 60):
            lines.append(f'files matching "{query}":')
            for idx, row in file_hits[:5]:
                top = self._top_symbols(idx, row["id"], 5)
                lines.append(f"  {self.loc(idx, row['path'])}{self._repo_tag(idx)} ({row['nlines']} lines)"
                             + (f" — {', '.join(top)}" if top else ""))
            if _looks_like_path(query) or not hits:
                if not hits:
                    return note + "\n".join(lines)
        if not hits:
            text = self._text_search(query, repo, limit=limit)
            if text:
                return note + text
            return note + self._no_match(query, repo)
        strong = [h for h in hits if h.score >= hits[0].score * 0.35 or h.why == "exact"]
        shown = strong[:limit]
        exact = [h for h in shown if h.why == "exact"]
        header = f'{len(shown)} match{"es" if len(shown) != 1 else ""} for "{query}"'
        if len(strong) > len(shown):
            header += f" (top {len(shown)} of {len(strong)}+)"
        lines.insert(0, header + ":")
        body = []
        for i, h in enumerate(shown, 1):
            r = h.row
            used = f" · used in {r['nfiles']} file{'s' if r['nfiles'] != 1 else ''}" if r["nfiles"] else ""
            role = " · test" if r["role"] == ROLE_TEST else ""
            body.append(f"{i}. {r['qname']} ({r['kind']}) {self.loc(h.idx, r['path'], r['line'], r['end'])}"
                        f"{self._repo_tag(h.idx)}{used}{role}")
            if i <= 5 and r["kind"] not in ("prop", "member"):
                sig = clip(r["sig"] or "", 110)
                if sig and sig != r["name"]:
                    body.append(f"   {sig}")
                if r["doc"] and i <= 3:
                    body.append(f"   // {clip(r['doc'], 100)}")
        lines[1:1] = body
        if len(strong) > len(shown) and exact:
            # a name defined in many places (one per app of a monorepo): list the rest as bare
            # locations, so the right one is always in the answer
            seen = {(id(h.idx), h.row["id"]) for h in shown}
            rest = [h for h in self._search(query, repo=repo, kind=kind, limit=80, exact_only=True)
                    if (id(h.idx), h.row["id"]) not in seen]
            same = [h for h in rest if h.row["name"] == query]
            rest = same or rest                     # `AppRouter` before `appRouter`
            if rest:
                locs = [f"{h.row['path']}:{h.row['line']}{self._repo_tag(h.idx)}" for h in rest[:24]]
                more = f" (+{len(rest) - 24} more — add a directory word to narrow)" if len(rest) > 24 else ""
                lines.insert(1 + len(body), f"also defined at: {', '.join(locs)}{more}")
                lines[0] = f'{len(shown) + len(rest)} definitions match "{query}", {len(shown)} shown in full:'
        if len(exact) == 1 and shown[0] is exact[0] and (len(shown) == 1 or shown[1].score < shown[0].score * 0.8):
            peek = self._peek(exact[0], max_lines=14)
            if peek:
                lines.append("")
                lines.extend(peek)
        return note + "\n".join(lines)

    def _top_symbols(self, idx: Index, fid: int, n: int) -> list[str]:
        rows = idx.conn().execute(
            "SELECT name FROM symbols WHERE file_id=? AND parent='' ORDER BY exported DESC, nfiles DESC, line LIMIT ?",
            (fid, n)).fetchall()
        return [r["name"] for r in rows]

    def _find_files(self, query: str, repo: str | None):
        q = norm_path(query.strip().strip("`'\""))
        q = re.sub(r":\d+(-\d+)?$", "", q)
        if not re.fullmatch(r"[\w@.\-/\[\]()+ ]+", q) or " " in q.strip():
            return []
        ql = q.lower().lstrip("./")
        out = []
        absq = ""
        if self.primary is not None and (q.startswith("../") or os.path.isabs(q)):
            absq = norm_path(os.path.normpath(os.path.join(self.primary.root, q))).lower()
        for idx in self._select(repo):
            root_l = idx.root.lower() + "/"
            if absq:
                if not absq.startswith(root_l):
                    continue
                rel = absq[len(root_l):]
            else:
                rel = ql[len(root_l):] if ql.startswith(root_l) else ql
            esc = rel.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            rows = idx.conn().execute(
                "SELECT * FROM files WHERE lower(path) = ? OR lower(path) LIKE ? ESCAPE '\\'"
                " OR lower(path) LIKE ? ESCAPE '\\' ORDER BY role, length(path) LIMIT 12",
                (rel, "%/" + esc, "%/" + esc + ".%")).fetchall()
            if not rows and ("/" in rel or "." in rel or len(rel) >= 4):
                rows = idx.conn().execute(
                    "SELECT * FROM files WHERE lower(path) LIKE ? ESCAPE '\\' ORDER BY role, length(path) LIMIT 8",
                    ("%" + esc + "%",)).fetchall()
                if "/" not in rel and "." not in rel:
                    rows = [r for r in rows if rel in r["path"].rsplit("/", 1)[-1].lower()]
            out.extend((idx, r) for r in rows)
        return out

    def _peek(self, hit: Hit, max_lines: int = 14) -> list[str]:
        r = hit.row
        n = r["end"] - r["line"] + 1
        take = n if n <= max_lines + 4 else max_lines
        src = hit.idx.read_lines(r["path"], r["line"], r["line"] + take - 1)
        if not src:
            return []
        out = [f"{r['line'] + i}| {clip_code(l)}" for i, l in enumerate(src)]
        if take < n:
            out.append(f"… {n - take} more lines — show {r['qname']}")
        return out

    def _no_match(self, query: str, repo: str | None) -> str:
        ql = query.lower()
        names = set()
        for idx in self._select(repo):
            c = idx.conn()
            for term in {ql[:2], ql[:3]} | {t[:3] for t in query_terms(query)}:
                if len(term) >= 2:
                    for r in c.execute("SELECT DISTINCT name FROM symbols WHERE lname LIKE ? LIMIT 800", (term + "%",)):
                        names.add(r["name"])
        close = difflib.get_close_matches(query, list(names), n=5, cutoff=0.6)
        msg = f'no match for "{query}" in the index or in file text.'
        if close:
            msg += " similar names: " + ", ".join(close)
        return msg

    def _text_search(self, query: str, repo: str | None, limit: int = 8, budget_s: float = 2.0) -> str:
        """Literal text search over indexed files (strings, comments, anything
        that is not a declared symbol). Results name the enclosing symbol."""
        needle = query.strip().strip("`")
        if len(needle) < 3:
            return ""
        low = needle.lower()
        t0 = time.time()
        found = []
        total = 0
        for idx in self._select(repo):
            c = idx.conn()
            for row in c.execute("SELECT id, path, role FROM files ORDER BY role, size").fetchall():
                if time.time() - t0 > budget_s:
                    break
                try:
                    text = idx.text(row["path"])
                except OSError:
                    continue
                if low not in text.lower():
                    continue
                per_file = 0
                for n, line in enumerate(text.split("\n"), 1):
                    if low in line.lower():
                        total += 1
                        per_file += 1
                        if len(found) < limit * 2 and per_file <= 3:
                            found.append((idx, row, n, line))
        if not found:
            return ""
        lines = [f'no symbol named "{needle}"; text matches ({total} line{"s" if total != 1 else ""}):']
        for idx, row, n, line in found[:limit]:
            owner = self._owner(idx, row["id"], n)
            lines.append(f"  {self.loc(idx, row['path'], n)}{self._repo_tag(idx)}"
                         f"{' in ' + owner if owner else ''}: {clip(line.strip(), 110)}")
        if total > limit:
            lines.append(f"  … {total - limit} more lines")
        return "\n".join(lines)

    def occurs(self, term: str, repo: str | None = None, budget_s: float = 1.5):
        """Does `term` appear anywhere in the indexed code, as a name or as text?
        True / False, or None when the files could not all be read in time."""
        low = term.strip().strip("`'\"").lower()
        if len(low) < 3:
            return None
        t0 = time.time()
        complete = True
        for idx in self._select(repo):
            c = idx.conn()
            if c.execute("SELECT 1 FROM symbols WHERE lname=? LIMIT 1", (low,)).fetchone() or \
                    c.execute("SELECT 1 FROM fterms WHERE term=? LIMIT 1", (low,)).fetchone():
                return True
            # as a whole word: "redis" must not be found inside "redistribute"
            word = re.compile(r"(?<![a-z0-9])" + re.escape(low) + r"(?![a-z0-9])")
            for row in c.execute("SELECT path FROM files").fetchall():
                if time.time() - t0 > budget_s:
                    complete = False
                    break
                try:
                    text = idx.text(row["path"]).lower()
                except OSError:
                    continue
                if low in text and word.search(text):
                    return True
        return False if complete else None

    def _owner(self, idx: Index, fid: int, line: int) -> str:
        row = idx.conn().execute(
            "SELECT qname FROM symbols WHERE file_id=? AND line<=? AND end>=? AND kind NOT IN ('prop','member')"
            " ORDER BY (end-line) LIMIT 1", (fid, line, line)).fetchone()
        return row["qname"] if row else ""

    # ── show ───────────────────────────────────────────────────────
    def show(self, target: str, repo: str | None = None, max_lines: int = 80) -> str:
        target, repo = _unsnap((target or "").strip().strip("`'\""), repo)
        target = (target or "").strip().strip("`'\"")
        if not target:
            return "show: give a symbol name, or a file path (optionally path:start-end)."
        max_lines = max(10, min(int(max_lines or 80), 400))
        note = self._status_note()
        m = _LOC_RE.match(norm_path(target))
        if m and (_looks_like_path(m.group("path")) or m.group("a")):
            files = self._find_files(m.group("path"), repo)
            if files:
                idx, row = files[0]
                self._refresh(idx, [row["path"]])
                row = idx.file_row(row["path"]) or row
                if m.group("a"):
                    a = int(m.group("a"))
                    b = int(m.group("b") or a + min(max_lines, 40) - 1)
                    return note + self._show_range(idx, row, a, min(b, a + max_lines - 1))
                others = [self.loc(i, r["path"]) for i, r in files[1:4]]
                return note + self._outline(idx, row, others)
        hit, alts = self._resolve_symbol(target, repo)
        if not hit or hit.row["name"] != target.split(".")[-1]:
            ext = self._external(target, repo)
            if ext:
                return note + self._show_external(ext, max_lines)
        if not hit:
            hits = self._search(target, repo=repo, limit=5)
            if hits:
                opts = "; ".join(f"{h.qname} {self.loc(h.idx, h.row['path'], h.row['line'])}" for h in hits[:5])
                return note + f'no symbol named "{target}". closest: {opts}'
            return note + self._no_match(target, repo)
        if self._refresh_hit(hit):
            hit, alts = self._resolve_symbol(target, repo)
            if not hit:
                return note + f'"{target}" no longer exists (file changed).'
        return note + self._show_symbol(hit, alts, max_lines)

    def _refresh_hit(self, hit: Hit) -> bool:
        try:
            changed = bool(hit.idx.refresh_paths([hit.row["path"]]))
            if changed and not os.path.exists(hit.idx.abspath(hit.row["path"])):
                # the file is gone, probably moved: whatever resolves next may be a different
                # symbol of the same name, so ask the caller to re-scan and try again
                self.missed = True
            return changed
        except Exception:
            return False

    def _show_range(self, idx: Index, row, a: int, b: int) -> str:
        src = idx.read_lines(row["path"], a, b)
        if not src:
            return f"{self.loc(idx, row['path'])}: no lines {a}-{b} (file has {row['nlines']} lines)."
        owner = self._owner(idx, row["id"], a)
        head = f"{self.loc(idx, row['path'], a, a + len(src) - 1)}" + (f" (in {owner})" if owner else "")
        return head + "\n" + "\n".join(f"{a + i}| {clip_code(l)}" for i, l in enumerate(src))

    def _show_symbol(self, hit: Hit, alts: list, max_lines: int) -> str:
        idx, r = hit.idx, hit.row
        n = r["end"] - r["line"] + 1
        lines = [f"{r['qname']} ({r['kind']}) {self.loc(idx, r['path'], r['line'], r['end'])}{self._repo_tag(idx)}"]
        if r["doc"]:
            lines.append(f"// {clip(r['doc'], 140)}")
        members = []
        if r["kind"] in ("class", "interface", "enum", "namespace") or (r["kind"] in ("type", "const") and n > max_lines):
            members = idx.conn().execute(
                "SELECT name, kind, line, end, sig FROM symbols WHERE file_id=? AND parent=? ORDER BY line",
                (r["file_id"], r["name"])).fetchall()
        if n <= max_lines:
            src = idx.read_lines(r["path"], r["line"], r["end"])
            lines.extend(f"{r['line'] + i}| {clip_code(l)}" for i, l in enumerate(src))
        elif members and r["kind"] == "class":
            head = idx.read_lines(r["path"], r["line"], r["line"] + 2)
            lines.extend(f"{r['line'] + i}| {clip_code(l)}" for i, l in enumerate(head))
            methods = [m for m in members if m["kind"] == "method"]
            props = [m for m in members if m["kind"] != "method"]
            lines.append(f"… {n} lines, {len(methods)} methods (name:line):")
            cap = 70
            row = []
            for m in methods[:cap]:
                row.append(f"{m['name']}:{m['line']}")
                if len(row) == 6:
                    lines.append("  " + ", ".join(row))
                    row = []
            if row:
                lines.append("  " + ", ".join(row))
            if len(methods) > cap:
                lines.append(f"  … {len(methods) - cap} more — find <name> to locate one")
            if props:
                lines.append("  props: " + clip(", ".join(p["name"] for p in props), 240))
            lines.append(f"→ show {r['name']}.<member> for one member")
        else:
            head_n = max_lines - 8
            src = idx.read_lines(r["path"], r["line"], r["line"] + head_n - 1)
            lines.extend(f"{r['line'] + i}| {clip_code(l)}" for i, l in enumerate(src))
            lines.append(f"… {n - head_n} more lines — show {self.path(idx, r['path'])}:{r['line'] + head_n}-{r['end']}")
        # relations footer
        if r["nrefs"]:
            users = []
            if r["nfiles"] <= 4 and r["kind"] != "method":
                # few enough to name here, which saves the follow-up `usages` call
                users = idx.conn().execute(
                    "SELECT f.path AS path, SUM(x.kind != 'import') AS n,"
                    " COALESCE(MIN(CASE WHEN x.kind != 'import' THEN x.line END), MIN(x.line)) AS line"
                    " FROM refs x JOIN files f ON f.id = x.file_id"
                    " WHERE x.to_file = ? AND x.to_name = ? GROUP BY f.path ORDER BY n DESC, f.path",
                    (r["file_id"], r["qname"])).fetchall()
            if users and len(users) == r["nfiles"]:
                lines.append("used by: " + ", ".join(
                    f"{self.path(idx, u['path'])}:{u['line']}" + (f" (+{u['n'] - 1})" if u["n"] > 1 else "")
                    for u in users) + f" → usages {r['qname']} for every line")
            else:
                lines.append(f"used by: {r['nrefs']} refs in {r['nfiles']} files → usages {r['qname']}")
        calls = self._callees(idx, r, limit=6 if r["kind"] == "class" else 10)
        if calls:
            lines.append("uses: " + ", ".join(calls))
        if alts:
            lines.append("same name elsewhere: " + "; ".join(
                f"{self.loc(a.idx, a.row['path'], a.row['line'])}" for a in alts[:4]))
        return "\n".join(lines)

    def _callees(self, idx: Index, r, limit: int = 10, with_loc: bool = True) -> list[str]:
        rows = self._callee_rows(idx, r["file_id"], r["qname"], r["kind"])
        out = []
        for row in rows[:limit]:
            if with_loc and row["path"] != r["path"]:
                out.append(f"{row['to_name']} ({self.path(idx, row['path'])}:{row['sline']})")
            else:
                out.append(f"{row['to_name']}" + (f" (:{row['sline']})" if with_loc else ""))
        if len(rows) > limit:
            out.append(f"+{len(rows) - limit} more")
        return out

    def _callee_rows(self, idx: Index, fid: int, qname: str, kind: str):
        like = qname.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + ".%"
        return idx.conn().execute(
            "SELECT r.to_name, r.to_file, f.path, s.line AS sline, s.kind AS skind, COUNT(*) AS n, MIN(r.line) AS first"
            " FROM refs r JOIN symbols s ON s.file_id = r.to_file AND s.qname = r.to_name"
            " JOIN files f ON f.id = r.to_file"
            " WHERE r.file_id = ? AND (r.from_name = ? OR r.from_name LIKE ? ESCAPE '\\')"
            " AND r.kind != 'import' AND NOT (r.to_file = ? AND r.to_name = ?)"
            " AND s.kind IN ('function','method','class','const','var','enum')"
            " GROUP BY r.to_file, r.to_name ORDER BY (r.kind IN ('call','new','jsx')) DESC, first LIMIT 40",
            (fid, qname, like if kind in ("class", "namespace") else qname, fid, qname)).fetchall()

    def _outline(self, idx: Index, row, others=()) -> str:
        c = idx.conn()
        syms = c.execute("SELECT * FROM symbols WHERE file_id=? ORDER BY line", (row["id"],)).fetchall()
        lines = [f"{self.loc(idx, row['path'])}{self._repo_tag(idx)} — {row['nlines']} lines, {row['lang']}"]
        deps = c.execute(
            "SELECT DISTINCT f.path FROM imports i JOIN files f ON f.id = i.target WHERE i.file_id=? LIMIT 12",
            (row["id"],)).fetchall()
        ext = c.execute("SELECT DISTINCT spec FROM imports WHERE file_id=? AND target IS NULL LIMIT 12",
                        (row["id"],)).fetchall()
        if deps:
            lines.append("imports: " + clip(", ".join(self.path(idx, d["path"]) for d in deps), 420))
        if ext:
            lines.append("external: " + clip(", ".join(e["spec"] for e in ext), 200))
        users = c.execute("SELECT COUNT(DISTINCT file_id) FROM imports WHERE target=?", (row["id"],)).fetchone()[0]
        if users:
            lines.append(f"imported by {users} file{'s' if users != 1 else ''}")
        tops = [s for s in syms if not s["parent"]]
        by_parent = defaultdict(list)
        for s in syms:
            if s["parent"]:
                by_parent[s["parent"]].append(s)
        budget = 60
        for s in tops:
            if budget <= 0:
                lines.append(f"… {len(tops)} top-level symbols in total")
                break
            mark = "" if s["exported"] else " (private)"
            lines.append(f"{s['line']}-{s['end']}  {s['kind']} {s['name']}{mark}")
            budget -= 1
            kids = [k for k in by_parent.get(s["name"], ()) if k["kind"] == "method"]
            if kids:
                lines.append("    " + clip(", ".join(f"{k['name']}:{k['line']}" for k in kids), 500))
                budget -= 1
        if 0 < row["nlines"] <= 30 and row["lang"] != "md":
            # a file this small is cheaper to show than to describe
            src = idx.read_lines(row["path"], 1, row["nlines"])
            if src:
                head = lines[0]
                lines = [head] + [f"{i + 1}| {clip_code(l)}" for i, l in enumerate(src)]
        if others:
            lines.append("other matches: " + ", ".join(others))
        return "\n".join(lines)

    # ── usages ─────────────────────────────────────────────────────
    def usages(self, symbol: str, repo: str | None = None, tests: bool = False, limit: int = 12) -> str:
        symbol, repo = _unsnap((symbol or "").strip().strip("`'\""), repo)
        symbol = (symbol or "").strip()
        if not symbol:
            return "usages: give a symbol name."
        note = self._status_note()
        hit, alts = self._resolve_symbol(symbol, repo)
        if not hit or hit.row["name"] != symbol.strip("`'\"").split(".")[-1]:
            ext = self._external(symbol.strip("`'\""), repo)
            if ext:
                return note + self._usages_external(ext, tests, limit)
        if not hit:
            hits = self._search(symbol, repo=repo, limit=5)
            if hits:
                return note + f'no symbol named "{symbol}". closest: ' + ", ".join(h.qname for h in hits[:5])
            text = self._text_search(symbol, repo, limit=8)
            return note + (text or self._no_match(symbol, repo))
        if self._refresh_hit(hit):
            # the defining file changed or is gone (edited, moved, branch switched)
            hit, alts = self._resolve_symbol(symbol, repo)
            if not hit:
                return note + f'"{symbol}" no longer exists (files changed).'
        idx, r = hit.idx, hit.row
        refs = self._collect_refs(idx, r)
        # the files we are about to quote may have been edited since the last pass
        stale = defaultdict(set)
        for s in refs["sites"]:
            stale[s["idx"]].add(s["path"])
        if sum(i.refresh_paths(list(ps)) or 0 for i, ps in stale.items()):
            hit, alts = self._resolve_symbol(symbol, repo)
            if not hit:
                return note + f'"{symbol}" no longer exists (files changed).'
            idx, r = hit.idx, hit.row
            refs = self._collect_refs(idx, r)
        sites = refs["sites"]
        header = f"usages of {r['qname']} ({r['kind']}) {self.loc(idx, r['path'], r['line'], r['end'])}{self._repo_tag(idx)}"
        if not sites:
            lines = [header + " — none found."]
            if r["kind"] in ("method", "prop", "member"):
                ni = refs.get("name_info") or {}
                if ni.get("skipped_files"):
                    also = list(ni.get("shared_with") or [])[:5] + (["built-in types"] if ni.get("builtin") else [])
                    lines.append(f"{ni['skipped_files']} files access .{r['name']}, but the name is also a member of "
                                 + ", ".join(also) + f" and none of them names {r['parent']}.")
                else:
                    lines.append("member accesses are matched by name; no `." + r["name"] + "` access found.")
            if not r["exported"]:
                lines.append("(not exported: only used inside its own file, if at all)")
            if alts:
                lines.append("same name elsewhere: " + "; ".join(
                    self.loc(a.idx, a.row["path"], a.row["line"]) for a in alts[:4]))
            return note + "\n".join(lines)
        extra = []
        ni = refs.get("name_info") or {}
        if ni.get("shared_with") or ni.get("builtin"):
            also = list(ni.get("shared_with") or [])[:5] + (["built-in types"] if ni.get("builtin") else [])
            msg = f".{r['name']} is also a member of " + ", ".join(also)
            if ni.get("skipped_files"):
                msg += (f"; {ni['skipped_files']} more file{'s' if ni['skipped_files'] != 1 else ''} access"
                        f" .{r['name']} without naming {r['parent']} and are not listed (check with grep if it matters)")
            extra.append(msg)
        if alts:
            extra.append("same name elsewhere: " + "; ".join(
                self.loc(a.idx, a.row["path"], a.row["line"]) for a in alts[:3]))
        return note + self._render_usages(header, sites, refs["via"], tests, limit, extra, refs.get("by_name"), idx)

    def _render_usages(self, header: str, sites: list, via: list, tests: bool, limit: int,
                       extra: list, by_name: bool, idx: Index | None) -> str:
        # refresh files we are about to quote so line numbers are current
        by_file: dict = defaultdict(list)
        for s in sites:
            by_file[(id(s["idx"]), s["path"])].append(s)
        prod = {k: v for k, v in by_file.items() if v[0]["role"] != ROLE_TEST}
        test = {k: v for k, v in by_file.items() if v[0]["role"] == ROLE_TEST}
        n_prod = sum(len(v) for v in prod.values())
        n_test = sum(len(v) for v in test.values())
        summary = f" — {n_prod} ref{'s' if n_prod != 1 else ''} in {len(prod)} file{'s' if len(prod) != 1 else ''}"
        if test:
            summary += f" (+{n_test} in {len(test)} test file{'s' if len(test) != 1 else ''})"
        lines = [header + summary]
        if via:
            lines.append("includes aliases: " + ", ".join(via))
        show_groups = dict(prod)
        if tests or not prod:
            show_groups.update(test)
        flagged = [s for v in show_groups.values() for s in v if s["flags"]]
        if flagged:
            lines.append("must stay in sync (exhaustive patterns):")
            seen = set()
            for s in flagged[:10]:
                key = (id(s["idx"]), s["path"], s["line"])
                if key in seen:
                    continue
                seen.add(key)
                text = self._line_text(s)
                lines.append(f"  {self.loc(s['idx'], s['path'], s['line'])}"
                             f"{' in ' + s['from'] if s['from'] else ''}: {clip(text, 100)}")
            if len(flagged) > 10:
                lines.append(f"  … {len(flagged) - 10} more flagged lines")
        total_sites = sum(len(v) for v in show_groups.values())
        verbose = total_sites <= 8
        groups = sorted(show_groups.values(),
                        key=lambda v: (v[0]["role"], idx is not None and v[0]["idx"] is not idx, -len(v), v[0]["path"]))
        limit = max(1, min(int(limit or 12), 40))
        # Files are numbered when there are several: a small model asked "which files" otherwise
        # loses one while copying, and the numbers can be checked against "in N files" above.
        numbered = len(groups) > 2
        for n, v in enumerate(groups[:limit], 1):
            first = v[0]
            p = self.path(first["idx"], first["path"])
            tag = " (test)" if first["role"] == ROLE_TEST else ""
            num = f"{n}. " if numbered else ""
            if verbose:
                for k, s in enumerate(v):
                    by = " ~name" if s.get("by_name") else ""
                    lead = num if k == 0 else " " * len(num)
                    lines.append(f"{lead}{p}:{s['line']}{tag} [{s['kind']}{by}]"
                                 f"{' in ' + s['from'] if s['from'] else ''}: {clip(self._line_text(s), 100)}")
                continue
            per_owner: dict = OrderedDict()
            for s in v:
                per_owner.setdefault(s["from"], []).append(s)
            parts = []
            for owner, ss in list(per_owner.items())[:6]:
                lns = sorted({s["line"] for s in ss})
                lnstr = ",".join(str(x) for x in lns[:5]) + ("…" if len(lns) > 5 else "")
                kinds = {s["kind"] for s in ss}
                note = " extends" if "extends" in kinds else ""
                parts.append(f"{owner or '(top level)'} {lnstr}{note}")
            more = f" · +{len(per_owner) - 6} more" if len(per_owner) > 6 else ""
            lines.append(f"{num}{p}{tag} ({len(v)}): " + " · ".join(parts) + more)
        if len(groups) > limit:
            # the remaining files, path only, grouped by directory: dir/{a.ts,b.ts}
            rest = groups[limit:]
            by_dir: dict = OrderedDict()
            for v in rest[:150]:
                p = self.path(v[0]["idx"], v[0]["path"])
                d, _, base = p.rpartition("/")
                by_dir.setdefault(d, []).append(base)
            chunks = []
            for d, names in by_dir.items():
                pre = f"{d}/" if d else ""
                chunks.append(f"{pre}{names[0]}" if len(names) == 1 else f"{pre}{{{','.join(names)}}}")
            more = f" … and {len(rest) - 150} more" if len(rest) > 150 else ""
            lines.append(f"+{len(rest)} more files: " + " ".join(chunks) + more)
        if test and not tests and prod:
            lines.append(f"tests: {len(test)} file{'s' if len(test) != 1 else ''} hidden (usages with tests=true)")
        if by_name:
            lines.append("~name = matched by member name, not by a resolved import")
        # who knew what: only said when another source than the built-in reader contributed
        other: dict = OrderedDict()
        for v in show_groups.values():
            for s in v:
                if s.get("layer", "scan") != "scan":
                    other[s["layer"]] = other.get(s["layer"], 0) + 1
        if other:
            from . import sources as _sources
            titles = {x.name: x.title for x in _sources.all_sources()}
            lines.append("of these, from " + ", ".join(f"{titles.get(k, k)}: {n}" for k, n in other.items()))
        lines.extend(extra)
        return "\n".join(lines)

    # ── symbols that live in an installed package (node_modules) ───
    def _external(self, name: str, repo: str | None = None):
        """A name the repository imports from a package it does not contain.
        Returns {"name", "spec", "importers": [(idx, path, role, [locals])], "decl"} or None."""
        if not re.fullmatch(r"[A-Za-z_$][\w$]*", name or ""):
            return None
        like = f'%"{name}"%'
        by_spec: dict = defaultdict(list)
        for idx in self._select(repo):
            for row in idx.conn().execute(
                    "SELECT i.spec, i.names, f.path, f.role FROM imports i JOIN files f ON f.id = i.file_id"
                    " WHERE i.target IS NULL AND i.names LIKE ? LIMIT 3000", (like,)):
                locals_ = [loc for imp, loc in json.loads(row["names"]) if imp == name]
                if locals_ and not row["spec"].startswith("."):
                    by_spec[row["spec"]].append((idx, row["path"], row["role"], locals_))
        if not by_spec:
            return None
        spec = max(by_spec, key=lambda k: len(by_spec[k]))
        importers = by_spec[spec]
        pkg = "/".join(spec.split("/")[:2]) if spec.startswith("@") else spec.split("/")[0]
        for other, rows in by_spec.items():            # sub-path imports of the same package
            if other != spec and (other == pkg or other.startswith(pkg + "/")):
                importers = importers + rows
        return {"name": name, "spec": spec, "pkg": pkg, "importers": importers,
                "decl": self._external_decl(name, spec, pkg, importers)}

    def _external_decl(self, name: str, spec: str, pkg: str, importers: list):
        """Find the declaration inside node_modules: (abs_path, Sym) or None."""
        idx, path, _, _ = importers[0]
        cur = os.path.dirname(idx.abspath(path))
        pkg_dir = ""
        for _ in range(12):
            cand = os.path.join(cur, "node_modules", pkg)
            if os.path.isdir(cand):
                pkg_dir = cand
                break
            parent = os.path.dirname(cur)
            if parent == cur:
                break
            cur = parent
        if not pkg_dir:
            return None
        entries = []
        sub = spec[len(pkg):].lstrip("/")
        try:
            with open(os.path.join(pkg_dir, "package.json"), encoding="utf-8-sig") as f:
                meta = json.load(f)
        except (OSError, ValueError):
            meta = {}
        if sub:
            entries += [sub, f"dist/{sub}", f"lib/{sub}", f"src/{sub}"]
        else:
            exp = meta.get("exports")
            if isinstance(exp, dict):
                root = exp.get(".", exp)
                if isinstance(root, dict):
                    for k in ("types", "typings", "import", "default", "require"):
                        v = root.get(k)
                        if isinstance(v, dict):
                            v = v.get("types") or v.get("default")
                        if isinstance(v, str):
                            entries.append(v)
            for k in ("types", "typings", "module", "main"):
                if isinstance(meta.get(k), str):
                    entries.append(meta[k])
            entries += ["index.d.ts", "dist/index.d.ts", "lib/index.d.ts", "src/index.ts", "index.js"]

        def candidates(base: str):
            base = os.path.normpath(base)
            stem = re.sub(r"\.(d\.ts|d\.mts|d\.cts|[cm]?jsx?|tsx?)$", "", base)
            for ext in (".d.ts", ".d.mts", ".ts", ".tsx", ".js", ".mjs", ".jsx"):
                yield stem + ext
            for ext in (".d.ts", ".ts", ".js"):
                yield os.path.join(stem, "index" + ext)
            yield base

        seen = set()
        queue = []
        for e in entries:
            for c in candidates(os.path.join(pkg_dir, e)):
                if os.path.isfile(c):
                    queue.append((c, name))
                    break
        steps = 0
        while queue and steps < 40:
            fpath, want = queue.pop(0)
            if (fpath, want) in seen:
                continue
            seen.add((fpath, want))
            steps += 1
            try:
                if os.path.getsize(fpath) > 3_000_000:
                    continue
                text = read_text(fpath)
            except OSError:
                continue
            try:
                sc = scan_js.scan(text, "ts")
            except RecursionError:
                continue
            local = sc.exports.get(want, want)
            for sym in sc.symbols:
                if sym.name == local and not sym.parent:
                    return (norm_path(fpath), sym)
            for imp in sc.imports:
                if not imp.spec.startswith("."):
                    continue
                nxt = None
                if imp.reexport and imp.star:
                    nxt = want
                else:
                    for imported, exported in imp.names:
                        if exported == local or (imp.reexport and exported == want):
                            nxt = imported
                            break
                if nxt is None:
                    continue
                for c in candidates(os.path.join(os.path.dirname(fpath), imp.spec)):
                    if os.path.isfile(c):
                        queue.append((c, nxt))
                        break
        return None

    def _external_header(self, ext: dict) -> str:
        nfiles = len({(id(i), p) for i, p, _, _ in ext["importers"]})
        head = f"{ext['name']} — external, from package '{ext['spec']}', imported in {nfiles} file{'s' if nfiles != 1 else ''}"
        if ext["decl"]:
            path, sym = ext["decl"]
            shown = self._display_abs(path)
            head = (f"{ext['name']} ({sym.kind}) {shown}:{sym.line}" + (f"-{sym.end}" if sym.end > sym.line else "")
                    + f" — external package '{ext['pkg']}', imported in {nfiles} file{'s' if nfiles != 1 else ''}")
        return head

    def _display_abs(self, path: str) -> str:
        p = self.primary
        if p is not None and not self.abs_paths and path.lower().startswith(p.root.lower() + "/"):
            return path[len(p.root) + 1:]
        return path

    def _show_external(self, ext: dict, max_lines: int) -> str:
        lines = [self._external_header(ext)]
        if ext["decl"]:
            path, sym = ext["decl"]
            n = sym.end - sym.line + 1
            take = min(n, max_lines)
            try:
                src = read_text(path).split("\n")[sym.line - 1: sym.line - 1 + take]
            except OSError:
                src = []
            lines.extend(f"{sym.line + i}| {clip_code(l)}" for i, l in enumerate(src))
            if take < n:
                lines.append(f"… {n - take} more lines — show {self._display_abs(path)}:{sym.line + take}-{sym.end}")
        else:
            lines.append("declaration not found on disk (is the package installed in node_modules?)")
        lines.append(f"→ usages {ext['name']} lists where this project uses it")
        return "\n".join(lines)

    def _usages_external(self, ext: dict, tests: bool, limit: int) -> str:
        from .index import _EXHAUSTIVE_BEFORE, _classify
        sites = []
        for idx, path, role, locals_ in ext["importers"]:
            pat = re.compile(r"(?<![\w$.])(?:" + "|".join(re.escape(l) for l in set(locals_)) + r")(?![\w$])")
            for line, owner, text, m in self._occurrences(idx, path, pat):
                sc = self._occ_cache[(idx.db_path, path)][1]
                ls = sc.line_starts[line - 1]
                code_line = sc.code[ls:].split("\n", 1)[0]
                col = m.start() - ls
                if any(im.line <= line <= max(im.end, im.line) for im in sc.imports):
                    continue
                sites.append({"idx": idx, "path": path, "role": role, "line": line, "from": owner,
                              "kind": _classify(code_line[:col], code_line[col + len(m.group(0)):], sc.lang, ""),
                              "flags": 1 if _EXHAUSTIVE_BEFORE.search(code_line[:col]) else 0,
                              "text": text, "by_name": False})
        header = "usages of " + self._external_header(ext)
        if not sites:
            return header + "\nimported but never used outside the import lines."
        return self._render_usages(header, sites, [], tests, limit, [], False, None)

    def _line_text(self, site) -> str:
        if site.get("text"):
            return site["text"]
        src = site["idx"].read_lines(site["path"], site["line"], site["line"])
        return src[0].strip() if src else ""

    def _collect_refs(self, idx: Index, r, follow_alias: bool = True) -> dict:
        """All known usage sites of a symbol: resolved references in its own
        repository, short type aliases of it, cross-repository importers, and
        (for members) by-name matches in files that use the parent."""
        c = idx.conn()
        sites = []
        seen = set()

        def add(i, path, role, line, owner, kind, flags, text="", by_name=False, layer="scan"):
            key = (id(i), path, line, kind)
            if key in seen:
                return
            seen.add(key)
            sites.append({"idx": i, "path": path, "role": role, "line": line, "from": owner or "",
                          "kind": kind, "flags": flags, "text": text, "by_name": by_name, "layer": layer})

        def rows_for(fid, qname, member=None):
            sql = ("SELECT r.*, f.path AS path, f.role AS role FROM refs r JOIN files f ON f.id=r.file_id"
                   " WHERE r.to_file=? AND r.to_name=? AND r.kind != 'import'")
            args = [fid, qname]
            if member is not None:
                sql += " AND r.member=?"
                args.append(member)
            return c.execute(sql + " ORDER BY f.role, f.path, r.line LIMIT 5000", args).fetchall()

        fid, qname = r["file_id"], r["qname"]
        if r["parent"] and r["kind"] in ("member", "prop", "method"):
            for row in rows_for(fid, r["parent"], member=r["name"]):
                add(idx, row["path"], row["role"], row["line"], row["from_name"], row["kind"], row["flags"], layer=row["layer"])
        for row in rows_for(fid, qname):
            add(idx, row["path"], row["role"], row["line"], row["from_name"], row["kind"], row["flags"], layer=row["layer"])
        via = []
        if follow_alias and not r["parent"] and r["kind"] in ("type", "enum", "const", "interface", "class", "var"):
            pat = re.compile(_ALIAS_TMPL.format(n=re.escape(r["name"])))
            alias_rows = c.execute(
                "SELECT DISTINCT s.* FROM refs x JOIN symbols s ON s.file_id = x.file_id AND s.qname = x.from_name"
                " WHERE x.to_file=? AND x.to_name=? AND s.kind IN ('type','const') AND s.parent=''"
                " AND (s.end - s.line) <= 2 LIMIT 20", (fid, qname)).fetchall()
            for a in alias_rows:
                src = " ".join(l.strip() for l in idx.read_lines(self._file(idx, a["file_id"])["path"], a["line"], a["end"]))
                if not pat.search(scan_js.strip_code(src)):
                    continue
                via.append(a["name"])
                for row in rows_for(a["file_id"], a["qname"]):
                    add(idx, row["path"], row["role"], row["line"], row["from_name"], row["kind"], row["flags"], layer=row["layer"])
        by_name = False
        name_info: dict = {}
        if r["parent"] and r["kind"] in ("method", "prop"):
            # exported instances (`export const api = new Parent()`): `api.member` is resolved through imports
            for inst in c.execute(
                    "SELECT DISTINCT s.file_id, s.qname FROM refs x JOIN symbols s ON s.file_id = x.file_id"
                    " AND s.qname = x.from_name AND s.line = x.line"
                    " WHERE x.to_file=? AND x.to_name=? AND x.kind IN ('new','type') AND s.parent=''"
                    " AND s.kind IN ('const','var') LIMIT 20", (fid, r["parent"])).fetchall():
                for row in rows_for(inst["file_id"], inst["qname"], member=r["name"]):
                    add(idx, row["path"], row["role"], row["line"], row["from_name"],
                        "call" if row["kind"] == "member" else row["kind"], row["flags"], layer=row["layer"])
            for s in self._member_by_name(idx, r, name_info):
                if (id(idx), s["path"], s["line"]) in {(k[0], k[1], k[2]) for k in seen}:
                    continue
                add(idx, s["path"], s["role"], s["line"], s["from"], s["kind"], 0, s["text"], by_name=True)
                by_name = True
        if r["exported"] and not r["parent"]:
            for s in self._cross_repo(idx, r):
                add(s["idx"], s["path"], s["role"], s["line"], s["from"], s["kind"], s["flags"], s["text"])
        return {"sites": sites, "via": via, "by_name": by_name, "name_info": name_info}

    def _scan(self, idx: Index, rel: str):
        """Cached (FileScan, mtime) for on-the-fly occurrence scans."""
        full = idx.abspath(rel)
        try:
            mtime = os.stat(full).st_mtime
        except OSError:
            if not idx.snapshot:
                return None
            mtime = 0.0
        key = (idx.db_path, rel)
        cached = self._occ_cache.get(key)
        if cached and cached[0] == mtime:
            self._occ_cache.move_to_end(key)
            return cached[1]
        try:
            text = idx.text(rel)
        except OSError:
            return None
        sc = scan_text(text, lang_of(rel))
        self._occ_cache[key] = (mtime, sc, text)
        while len(self._occ_cache) > 300:
            self._occ_cache.popitem(last=False)
        return sc

    def _occurrences(self, idx: Index, rel: str, pattern: re.Pattern):
        """(line, enclosing symbol, source line) for each code match in a file."""
        sc = self._scan(idx, rel)
        if sc is None:
            return []
        text = self._occ_cache[(idx.db_path, rel)][2]
        src_lines = text.split("\n")
        owners = [(s.line, s.end, f"{s.parent}.{s.name}" if s.parent else s.name)
                  for s in sc.symbols if s.kind not in ("prop", "member")]
        out = []
        at_name = "n" in pattern.groupindex
        for m in pattern.finditer(sc.code):
            line = sc.line_of(m.start("n") if at_name else m.start())
            owner, best = "", 10 ** 9
            for a, b, q in owners:
                if a <= line <= b and (b - a) < best:
                    owner, best = q, b - a
            out.append((line, owner, src_lines[line - 1].strip() if line <= len(src_lines) else "", m))
        return out

    def _member_by_name(self, idx: Index, r, info: dict | None = None) -> list:
        """`.name` occurrences that may be this member.

        When no other type declares a member with this name, every access in
        the repository is listed. When the name is shared (`render`, `get`),
        only files that also reference the parent type are listed, and `info`
        says how many other accessing files were left out."""
        c = idx.conn()
        typed = c.execute(
            "SELECT DISTINCT f.id, f.path, f.role FROM refs x JOIN files f ON f.id = x.file_id"
            " WHERE x.to_file=? AND x.to_name=? ORDER BY f.role LIMIT 400", (r["file_id"], r["parent"])).fetchall()
        accessing = c.execute(
            "SELECT DISTINCT f.id, f.path, f.role FROM maccess a JOIN files f ON f.id = a.file_id"
            " WHERE a.name=? ORDER BY f.role, f.path LIMIT 600", (r["name"],)).fetchall()
        others = [x["parent"] for x in c.execute(
            "SELECT DISTINCT parent FROM symbols WHERE name=? AND parent != '' AND parent != ?"
            " AND kind IN ('method','prop','member') LIMIT 12", (r["name"], r["parent"]))]
        own = self._file(idx, r["file_id"])
        name = r["name"]
        builtin = name in BUILTIN_MEMBERS
        ambiguous = bool(others) or builtin
        typed_paths = {f["path"] for f in typed} | {own["path"]}
        cand = {own["path"]: own["role"]}
        for f in accessing:
            cand[f["path"]] = f["role"]
        # how instances of the parent are usually named: `scene` for Scene,
        # `wsClient` / `client` for WsClient, `trail` for AnimatedTrail
        words = split_identifier(r["parent"])
        tail = words[-1].lower() if words else ""
        full = r["parent"].lower()
        skipped = set()
        receivers = set()
        declared = set()        # the same names with their original case
        if ambiguous:
            # names declared with the parent's type anywhere it is referenced:
            # `bar = new Toolbar()`, `store: Store`, `(scene: Scene) =>`
            decl = re.compile(r"([A-Za-z_$][\w$]*)\s*[?!]?\s*(?::\s*(?:readonly\s+)?|=\s*(?:await\s+)?(?:new\s+)?)"
                              + re.escape(r["parent"]) + r"(?![\w$])")
            for path in list(typed_paths)[:150]:
                sc = self._scan(idx, path)
                if sc is not None:
                    for m in decl.finditer(sc.code):
                        receivers.add(m.group(1).lower())
                        declared.add(m.group(1))
            receivers -= {"this", "super", "return", "typeof", "extends", "new"}
        pat = re.compile(r"([A-Za-z_$][\w$]*)?\s*\??\.\s*(?P<n>" + re.escape(name) + r")(?![\w$])")
        other_tails = set()
        for o in others:
            ow = split_identifier(o)
            other_tails.add(o.lower())
            if ow and len(ow[-1]) > 2:
                other_tails.add(ow[-1].lower())
        other_tails -= {tail, full}
        out = []
        for path, role in cand.items():
            for line, owner, text, m in self._occurrences(idx, path, pat):
                if path == own["path"] and line == r["line"]:
                    continue
                raw = m.group(1) or ""
                recv = raw.lower()
                if raw[:1].isupper() and raw != r["parent"] and raw not in declared:
                    continue            # `OtherClass.name(...)`: a static member of something else
                if ambiguous:
                    rwords = split_identifier(raw)
                    rtail = rwords[-1].lower() if rwords else ""
                    named = bool(recv) and (recv == full or recv in receivers or (len(tail) > 2 and rtail == tail))
                    theirs = bool(recv) and not named and (recv in other_tails or rtail in other_tails)
                    if theirs or (not named and (builtin or path not in typed_paths or recv in ("this", "super", ""))):
                        skipped.add(path)
                        continue
                sc = self._occ_cache[(idx.db_path, path)][1]
                after = sc.code[m.end():m.end() + 3].lstrip()
                out.append({"path": path, "role": role, "line": line, "from": owner,
                            "kind": "call" if after.startswith("(") else "ref", "text": text})
                if len(out) >= 3000:
                    break
        if info is not None and ambiguous:
            info.update(shared_with=others, builtin=builtin,
                        skipped_files=len(skipped - {s["path"] for s in out}))
        return out

    def _foreign_imports(self, idx: Index, other: Index) -> list:
        """Imports in `other` that are unresolved there but resolve into `idx`
        (through one of its package names, or a Python top-level package)."""
        key = ("fi", idx.db_path, other.db_path, idx.meta("built_at"), other.meta("built_at"))
        cached = self._occ_cache.get(key)
        if cached is not None:
            return cached
        from .index import SpecResolver
        conn = idx.conn()
        files = {r["path"]: r["id"] for r in conn.execute("SELECT id, path FROM files")}
        resolver = SpecResolver(conn, files)
        pkgs = [p["name"] for p in conn.execute("SELECT name FROM packages") if p["name"]]
        out = []
        for row in other.conn().execute(
                "SELECT i.spec, i.names, f.path, f.role, f.lang FROM imports i JOIN files f ON f.id = i.file_id"
                " WHERE i.target IS NULL").fetchall():
            spec = row["spec"]
            if not spec or spec.startswith("."):
                continue
            if row["lang"] == "py":
                tgt = resolver.resolve("", spec, "py")
            elif any(spec == p or spec.startswith(p + "/") for p in pkgs):
                tgt = resolver.resolve("", spec, row["lang"])
            else:
                continue
            if tgt is not None:
                out.append((row["path"], row["role"], json.loads(row["names"]), tgt))
        self._occ_cache[key] = out
        return out

    def _export_resolver(self, idx: Index):
        key = ("er", idx.db_path, idx.meta("built_at"))
        res = self._occ_cache.get(key)
        if res is None:
            from .index import _ExportResolver
            res = self._occ_cache[key] = _ExportResolver(idx.conn())
        return res

    def _cross_repo(self, idx: Index, r) -> list:
        """Usages in *other* repositories of the workspace that import this
        symbol from this repository."""
        if len(self.indexes) < 2:
            return []
        from .index import _EXHAUSTIVE_BEFORE, _classify
        want = (r["file_id"], r["qname"])
        name = r["name"]
        resolver = self._export_resolver(idx)
        out = []
        for other in self.indexes:
            if other is idx:
                continue
            for path, role, names, tgt in self._foreign_imports(idx, other):
                pats = []
                for imported, local in names:
                    if imported == "*":
                        if resolver.resolve(tgt, name) == want:
                            pats.append(re.escape(local) + r"\s*\.\s*" + re.escape(name))
                    elif resolver.resolve(tgt, imported) == want:
                        pats.append(re.escape(local))
                if not pats:
                    continue
                pat = re.compile(r"(?<![\w$.])(?:" + "|".join(pats) + r")(?![\w$])")
                for line, owner, text, m in self._occurrences(other, path, pat):
                    sc = self._occ_cache[(other.db_path, path)][1]
                    ls = sc.line_starts[line - 1]
                    code_line = sc.code[ls:].split("\n", 1)[0]
                    if any(im.line <= line <= max(im.end, im.line) for im in sc.imports):
                        continue
                    col = m.start() - ls
                    kind = _classify(code_line[:col], code_line[col + len(m.group(0)):], sc.lang, "")
                    flags = 1 if _EXHAUSTIVE_BEFORE.search(code_line[:col]) else 0
                    out.append({"idx": other, "path": path, "role": role, "line": line,
                                "from": owner, "kind": kind, "flags": flags, "text": text})
        return out

    # ── map ────────────────────────────────────────────────────────
    def map(self, path: str = "", repo: str | None = None) -> str:
        path, repo = _unsnap((path or "").strip().strip("`'\""), repo)
        note = self._status_note()
        path = norm_path((path or "").strip().strip("`'\"")).rstrip("/")
        if path in (".", "/"):
            path = ""
        if path.lower() in ("areas", "area", "parts") and not any(
                i.conn().execute("SELECT 1 FROM files WHERE path LIKE ? LIMIT 1", (path + "/%",)).fetchone()
                for i in self._select(repo)):
            return note + self._map_areas(repo)
        if not path:
            chosen = self._select(repo)
            if repo or len(chosen) == 1:
                return note + "\n\n".join(self._map_repo(idx) for idx in chosen)
            parts = [self._map_repo(self.primary)]
            others = [i for i in chosen if i is not self.primary]
            if others:
                lines = ["other repositories in this workspace (pass repo=<name> to any tool):"]
                for i in others:
                    nf = i.conn().execute("SELECT COUNT(*) FROM files").fetchone()[0]
                    pk = [p["name"] for p in i.conn().execute("SELECT name FROM packages WHERE name != '' LIMIT 4")]
                    rev = i.revision()
                    if getattr(i, "remote", False):
                        where = (f"snapshot of {rev}" if rev else "snapshot") + ", not on disk: read it with show"
                    else:
                        where = i.root + (f" ({rev})" if rev else "")
                    lines.append(f"  {i.name} — {where} · {nf} files" + (f" · provides {', '.join(pk)}" if pk else ""))
                parts.append("\n".join(lines))
            return note + "\n\n".join(parts)
        for idx in self._select(repo):
            rel = path
            if rel.lower().startswith(idx.root.lower() + "/"):
                rel = rel[len(idx.root) + 1:]
            row = idx.file_row(rel)
            if row:
                self._refresh(idx, [rel])
                return note + self._outline(idx, idx.file_row(rel) or row)
            n = idx.conn().execute("SELECT COUNT(*) FROM files WHERE path LIKE ?", (rel + "/%",)).fetchone()[0]
            if n:
                return note + self._map_dir(idx, rel)
        files = self._find_files(path, repo)
        if files:
            idx, row = files[0]
            return note + self._outline(idx, row, [self.loc(i, r["path"]) for i, r in files[1:4]])
        # directory name fragment
        for idx in self._select(repo):
            row = idx.conn().execute(
                "SELECT path FROM files WHERE path LIKE ? ORDER BY length(path) LIMIT 1", (f"%{path}/%",)).fetchone()
            if row:
                p = row["path"]
                return note + self._map_dir(idx, p[: p.find(path) + len(path)])
        self.missed = True
        return note + f'map: no file or directory matching "{path}".'

    def areas(self, repo: str | None = None) -> list:
        """The parts of the repository a question is about (see areas.py); [] when it has none."""
        idx = self._select(repo)[0] if repo and self.indexes else self.primary
        return areas_mod.load(idx) if idx is not None else []

    def _map_areas(self, repo: str | None = None, max_tokens: int = 1250) -> str:
        found = self.areas(repo)
        if not found:
            self.missed = True
            return ("map areas: this repository has no areas (it is small enough for `map` alone, "
                    "or the areas source is switched off).")
        idx = self._select(repo)[0] if repo else self.primary
        head = (f"areas of {idx.name} — {len(found)} parts, folders grouped by what they reference"
                f"{self._repo_tag(idx)}:")
        tail = "→ map <folder> to look inside one, find <words> to search"
        body = areas_mod.menu(found, 3)
        if est_tokens(body) > max_tokens:
            # No room for all of it. The folders are what a part is recognised by (the names are made from
            # their words), so the names go first, then the last folder of the longest lines.
            lists = [[f for f, _n in a["folders"][:3]] for a in found]

            def render() -> str:
                return "\n".join(f"{k}. " + ", ".join(fs) for k, fs in enumerate(lists, 1))
            body = render()
            while est_tokens(body) > max_tokens:
                k = max(range(len(lists)), key=lambda i: (len(lists[i]), len(", ".join(lists[i]))))
                if len(lists[k]) <= 1:
                    break
                lists[k].pop()
                body = render()
        return f"{head}\n{body}\n{tail}"

    def _map_repo(self, idx: Index) -> str:
        c = idx.conn()
        nfiles = c.execute("SELECT COUNT(*) FROM files").fetchone()[0]
        nsyms = c.execute("SELECT COUNT(*) FROM symbols").fetchone()[0]
        langs = c.execute("SELECT lang, COUNT(*) n FROM files GROUP BY lang ORDER BY n DESC").fetchall()
        lines = [f"repo {idx.name} — {self.path(idx, '') or '.'} · {nfiles} files"
                 f" ({', '.join(f'{l[0]} {l[1]}' for l in langs[:5])}) · {nsyms} symbols"]
        rev = idx.revision()
        if idx.remote and rev:
            # a snapshot is someone else's checkout: say which, so nobody reads it as their branch
            age = idx.age_days()
            lines[0] += f" · snapshot of {rev}" + (f", {int(age)} days old" if age and age >= 1 else "")
        summary = c.execute("SELECT text FROM notes WHERE key='' AND kind='summary' LIMIT 1").fetchone()
        if summary:
            lines.append(summary["text"])
        pkgs = c.execute("SELECT name, dir FROM packages WHERE name != '' ORDER BY length(dir), name LIMIT 40").fetchall()
        pkgs = [p for p in pkgs if c.execute("SELECT 1 FROM files WHERE path LIKE ? LIMIT 1",
                                             ((p["dir"] + "/%") if p["dir"] else "%",)).fetchone()]
        if len(pkgs) > 1:
            lines.append("packages: " + clip(", ".join(f"{p['name']} ({p['dir'] or '.'})" for p in pkgs[:14]), 520)
                         + (f" +{len(pkgs) - 14} more" if len(pkgs) > 14 else ""))
        lines.append("layout:")
        lines.extend(self._dir_lines(idx, "", depth_budget=14))
        hubs = c.execute(
            "SELECT s.qname, s.kind, s.nfiles, s.line, f.path FROM symbols s JOIN files f ON f.id=s.file_id"
            " WHERE f.role=0 AND s.parent='' AND s.nfiles > 1 ORDER BY s.nfiles DESC LIMIT 10").fetchall()
        if hubs:
            lines.append("most used: " + " · ".join(
                f"{h['qname']} ({h['nfiles']} files, {self.path(idx, h['path'])}:{h['line']})" for h in hubs))
        flows = [n["text"] for n in c.execute("SELECT text FROM notes WHERE kind='flow' LIMIT 4")]
        if flows:
            lines.append("main flows: " + " | ".join(flows))
        areas = [n["text"] for n in c.execute("SELECT text FROM notes WHERE kind='area' LIMIT 8")]
        if areas:
            lines.append("areas:")
            lines.extend("  " + clip(a, 160) for a in areas)
        entries = c.execute(
            "SELECT f.path, COUNT(*) n FROM files f LEFT JOIN imports i ON i.target = f.id"
            " WHERE f.role=0 AND (f.path LIKE '%main.%' OR f.path LIKE '%index.%' OR f.path LIKE '%app.%'"
            " OR f.path LIKE '%cli.%' OR f.path LIKE '%__main__.py' OR f.path LIKE '%server.%')"
            " GROUP BY f.id ORDER BY length(f.path) LIMIT 6").fetchall()
        if entries:
            lines.append("likely entry points: " + ", ".join(self.path(idx, e["path"]) for e in entries))
        nareas = c.execute("SELECT COUNT(*) FROM notes WHERE kind=?", (areas_mod.KIND,)).fetchone()[0]
        if nareas:
            lines.append(f"parts by feature: {nareas} → map areas")
        lines.append("→ map <dir> for a folder, show <file> for an outline, find <words> to search")
        return "\n".join(lines)

    def _dir_lines(self, idx: Index, base: str, depth_budget: int = 14) -> list[str]:
        c = idx.conn()
        like = (base + "/%") if base else "%"
        rows = c.execute("SELECT path, role, nlines FROM files WHERE path LIKE ?", (like,)).fetchall()
        dirs: dict = defaultdict(lambda: [0, 0, 0])
        files_here = []
        plen = len(base) + 1 if base else 0
        for r in rows:
            rest = r["path"][plen:]
            if "/" in rest:
                d = dirs[rest.split("/", 1)[0]]
                d[0] += 1
                d[1] += r["nlines"] or 0
                d[2] += 1 if r["role"] == ROLE_TEST else 0
            else:
                files_here.append(r)
        out = []
        ordered = sorted(dirs.items(), key=lambda kv: -kv[1][0])
        for name, (n, nl, nt) in ordered[:depth_budget]:
            full = f"{base}/{name}" if base else name
            summary = c.execute("SELECT text FROM notes WHERE key=? AND kind='summary' LIMIT 1", (full,)).fetchone()
            if summary:
                desc = summary["text"]
            else:
                tops = c.execute(
                    "SELECT s.name FROM symbols s JOIN files f ON f.id=s.file_id WHERE f.path LIKE ? AND s.parent=''"
                    " AND s.exported=1 AND f.role=0 GROUP BY s.name ORDER BY MAX(s.nfiles) DESC LIMIT 5",
                    (full + "/%",)).fetchall()
                desc = ", ".join(t["name"] for t in tops)
            tag = " (tests)" if nt and nt >= n * 0.7 else ""
            out.append(f"  {full}/ — {n} files{tag}" + (f": {clip(desc, 110)}" if desc else ""))
        if len(ordered) > depth_budget:
            out.append(f"  … {len(ordered) - depth_budget} more directories")
        if files_here:
            names = ", ".join(f["path"][plen:] for f in sorted(files_here, key=lambda f: f["path"])[:12])
            out.append(f"  files: {names}" + (f" +{len(files_here) - 12} more" if len(files_here) > 12 else ""))
        return out

    def _map_dir(self, idx: Index, base: str) -> str:
        c = idx.conn()
        n = c.execute("SELECT COUNT(*) FROM files WHERE path LIKE ?", (base + "/%",)).fetchone()[0]
        lines = [f"{self.path(idx, base)}/ — {n} files{self._repo_tag(idx)}"]
        summary = c.execute("SELECT text FROM notes WHERE key=? AND kind='summary' LIMIT 1", (base,)).fetchone()
        if summary:
            lines.append(summary["text"])
        sub = self._dir_lines(idx, base, depth_budget=12)
        dir_lines = [l for l in sub if not l.startswith("  files:")]
        lines.extend(dir_lines)
        files = c.execute("SELECT * FROM files WHERE path LIKE ? AND path NOT LIKE ? ORDER BY role, path LIMIT 40",
                          (base + "/%", base + "/%/%")).fetchall()
        for f in files[:30]:
            tops = self._top_symbols(idx, f["id"], 6)
            lines.append(f"  {f['path'][len(base) + 1:]} ({f['nlines']}): {clip(', '.join(tops), 100)}")
        if len(files) > 30:
            lines.append(f"  … more files")
        return "\n".join(lines)

    # ── trace ──────────────────────────────────────────────────────
    def trace(self, source: str, target: str = "", repo: str | None = None, depth: int = 2) -> str:
        source, repo = _unsnap((source or "").strip().strip("`'\""), repo)
        source = (source or "").strip()
        if not source:
            return "trace: give a symbol (and optionally a second symbol to connect to)."
        note = self._status_note()
        hit, _ = self._resolve_symbol(source, repo)
        if hit and self._refresh_hit(hit):
            hit, _ = self._resolve_symbol(source, repo)
        if not hit:
            return note + f'trace: no symbol named "{source}".'
        if target:
            dst, _ = self._resolve_symbol(target, repo)
            if dst and self._refresh_hit(dst):
                dst, _ = self._resolve_symbol(target, repo)
            if not dst:
                return note + f'trace: no symbol named "{target}".'
            return note + self._trace_path(hit, dst)
        idx, r = hit.idx, hit.row
        depth = max(1, min(int(depth or 2), 3))
        lines = [f"{r['qname']} ({r['kind']}) {self.loc(idx, r['path'], r['line'], r['end'])} uses:"]
        seen = {(r["file_id"], r["qname"])}
        budget = [40]

        def walk(fid, qname, kind, level):
            rows = self._callee_rows(idx, fid, qname, kind)
            for row in rows:
                if budget[0] <= 0:
                    return
                key = (row["to_file"], row["to_name"])
                again = key in seen
                seen.add(key)
                lines.append(f"{'  ' * level}{row['to_name']} ({row['skind']}) {self.path(idx, row['path'])}:{row['sline']}"
                             + (" ↑" if again else ""))
                budget[0] -= 1
                if not again and level < depth and row["skind"] in ("function", "method"):
                    walk(row["to_file"], row["to_name"], row["skind"], level + 1)

        walk(r["file_id"], r["qname"], r["kind"], 1)
        if len(lines) == 1:
            lines.append("  (nothing resolved — it may only use local variables or external packages)")
        if budget[0] <= 0:
            lines.append("  … truncated")
        return note + "\n".join(lines)

    def _trace_path(self, src: Hit, dst: Hit) -> str:
        if src.idx is not dst.idx:
            return "trace: the two symbols live in different repositories; use usages on the shared symbol instead."
        idx = src.idx
        c = idx.conn()
        start = (src.row["file_id"], src.row["qname"])
        goal = (dst.row["file_id"], dst.row["qname"])

        def neighbours(node, forward=True):
            fid, q = node
            if forward:
                rows = c.execute(
                    "SELECT DISTINCT to_file, to_name, MIN(line) AS line FROM refs WHERE file_id=? AND"
                    " (from_name=? OR from_name LIKE ?) AND kind != 'import' AND to_name != '' GROUP BY to_file, to_name",
                    (fid, q, q + ".%")).fetchall()
                return [((r["to_file"], r["to_name"]), (fid, r["line"])) for r in rows]
            rows = c.execute(
                "SELECT DISTINCT file_id, from_name, MIN(line) AS line FROM refs WHERE to_file=? AND to_name=?"
                " AND kind != 'import' AND from_name != '' GROUP BY file_id, from_name", (fid, q)).fetchall()
            return [((r["file_id"], r["from_name"].split(".")[0] if False else r["from_name"]), (r["file_id"], r["line"]))
                    for r in rows]

        def bfs(a, b, forward):
            prev = {a: None}
            frontier = [a]
            for _ in range(7):
                nxt = []
                for node in frontier:
                    for nb, site in neighbours(node, forward):
                        if nb in prev:
                            continue
                        prev[nb] = (node, site)
                        if nb == b:
                            chain = [(nb, None)]
                            cur = nb
                            while prev[cur] is not None:
                                p, s = prev[cur]
                                chain.append((p, s))
                                cur = p
                            return list(reversed(chain))
                        nxt.append(nb)
                        if len(prev) > 6000:
                            return None
                frontier = nxt
                if not frontier:
                    break
            return None

        chain = bfs(start, goal, True)
        direction = "uses"
        if not chain:
            chain = bfs(goal, start, True)
            direction = "is used by"
        if not chain:
            return (f"trace: no path between {src.qname} and {dst.qname} within 7 hops "
                    f"(dynamic dispatch and callbacks are not followed).")
        names = []
        lines = [f"{src.qname} {direction} {dst.qname} — {len(chain) - 1} hop{'s' if len(chain) != 2 else ''}:"]
        for (fid, q), site in chain:
            f = self._file(idx, fid)
            sym = c.execute("SELECT line, end FROM symbols WHERE file_id=? AND qname=?", (fid, q)).fetchone()
            loc = self.loc(idx, f["path"], sym["line"], sym["end"]) if sym else self.path(idx, f["path"])
            call = f"  (reaches next at line {site[1]})" if site else ""
            lines.append(f"  {q or '(module)'} {loc}{call}")
            names.append(q)
        return "\n".join(lines)


def _looks_like_path(q: str) -> bool:
    q = q.strip()
    if " " in q:
        return False
    return "/" in q or "\\" in q or bool(re.search(r"\.(tsx?|jsx?|mjs|cjs|py|json|md|ya?ml)$", q, re.I))


def clip_code(line: str, width: int = 160) -> str:
    line = line.rstrip().replace("\t", "  ")
    return line if len(line) <= width else line[: width - 1] + "…"
