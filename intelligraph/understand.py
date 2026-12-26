"""Reading questions the way people type them.

People do not write `createStore`. They write "create store", "createstore", "creat store" and
"CreateStroe", in the middle of a rambling sentence with misspelt question words. This module
maps what was typed onto names that exist in the index, so a slip can only ever be "corrected"
to real code, and it reports every such guess so the answer can say what was assumed.

No model is involved here. `chat.gather` adds one model call on top when these rules are unsure.
"""

from __future__ import annotations

import os
import re
from collections import Counter

from .textutil import STOPWORDS, split_identifier, stem

# Everyday words that are never a misspelt code name, however close one happens to be
# ("crash" is one letter from `trash`). Deliberately small: a word that occurs in the code
# is never corrected anyway.
COMMON = frozenset("""
able above across actually again against ago almost alone along already also although always
among another answer anything anyway around away back bad basically because become before
begin behind being below best better between big both break bring broken build call came
cannot case cause certain change check clear click close cool come common complete confusing
consider continue correct could course crash current cut day deal decide different difficult
doing done down during each early easy either else end enough even ever every everything
exactly example expect explain fact fail fall far fast feel few figure final first fix follow
found full further general getting give given goes going gone good great guess half hand
handle happen hard have having hello help here high honestly hope however idea important
instead interesting issue just keep kind know known large last late later least leave left
less let level like likely line little local long longer look looks lost made main make many
matter maybe mean means might mind miss more most move much must name near need never next
nice nothing notice number often okay once only open order other otherwise over part past
people perhaps place plain point possible pretty probably problem proper properly quick quite
rather read ready real really reason right round same seem seen sense several short should
simple simply since slow small some someone something sometimes somewhere soon sorry sort
sound start still stop stuff such sure take talk tell than thank thanks their there thing
things think though thought through time today together told tomorrow took toward tried true
trying turn under understand until upon usual usually very wait want watch week well went
were what whatever when whenever where whether which while whole whose wide will wish with
within without wonder wont word worry worse worst would write wrong year yeah yesterday yet
button user users page screen click clicks app application project repo repository codebase
please brief short summary summarise summarize written language documentation security
performance tests testing bug bugs error errors
""".split())

# Words that decide what kind of question it is. A misspelt one ("usess", "chnage", "definde")
# is put right before the question is classified.
CUES = ("uses", "used", "using", "usage", "usages", "calls", "called", "calling", "caller", "callers",
        "references", "referenced", "imports", "imported", "depends", "dependents", "impact", "break",
        "breaks", "breaking", "affected", "change", "changed", "changing", "remove", "delete", "rename",
        "refactor", "modify", "touch", "defined", "definition", "declared", "overview", "architecture",
        "structure", "organized", "organised", "layout", "where", "what", "which", "works", "explain",
        "safe", "update", "updated")


def norm_key(text: str) -> str:
    """`createStore`, `create_store`, `create-store` and "create store" all become `createstore`."""
    return re.sub(r"[^a-z0-9]", "", text.lower())


def edit_distance(a: str, b: str, limit: int) -> int:
    """Edits between two words, counting two swapped letters as one. Returns limit+1 when above the limit."""
    if abs(len(a) - len(b)) > limit:
        return limit + 1
    prev2, prev = None, list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i] + [0] * len(b)
        best = cur[0]
        for j, cb in enumerate(b, 1):
            cost = 0 if ca == cb else 1
            v = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost)
            if prev2 is not None and i > 1 and j > 1 and ca == b[j - 2] and a[i - 2] == cb:
                v = min(v, prev2[j - 2] + 1)
            cur[j] = v
            best = min(best, v)
        if best > limit:
            return limit + 1
        prev2, prev = prev, cur
    return prev[-1]


def _grams(key: str) -> list[str]:
    padded = f"^{key}$"
    return [padded[i:i + 3] for i in range(len(padded) - 2)]


def allowed_edits(key: str) -> int:
    """Short words differ by one letter from too many others; long names can take two slips."""
    return 0 if len(key) < 5 else (1 if len(key) < 9 else 2)


class NameTable:
    """Every symbol name of one index under its normalised key, with a trigram index for near matches."""

    def __init__(self, idx):
        c = idx.conn()
        self.names: dict = {}
        for r in c.execute("SELECT s.name, s.parent, s.exported, s.nfiles, f.role FROM symbols s"
                           " JOIN files f ON f.id=s.file_id WHERE length(s.name) >= 4"):
            key = norm_key(r["name"])
            if len(key) < 4:
                continue
            weight = (2 if r["role"] == 0 else 0) + (1 if r["exported"] else 0) + (0 if r["parent"] else 1) \
                + min(3, (r["nfiles"] or 0) / 4)
            best = self.names.get(key)
            if best is None or weight > best[1]:
                self.names[key] = (r["name"], weight)
        self.by_gram: dict = {}
        for key in self.names:
            for g in set(_grams(key)):
                self.by_gram.setdefault(g, []).append(key)
        self.terms = {r[0] for r in c.execute("SELECT DISTINCT term FROM terms")}
        self.terms |= {r[0] for r in c.execute("SELECT DISTINCT term FROM fterms")}
        self.term_by_gram: dict = {}
        for t in self.terms:
            if len(t) >= 5 and t.isalpha():
                for g in set(_grams(t)):
                    self.term_by_gram.setdefault(g, []).append(t)

    def exact(self, key: str):
        hit = self.names.get(key)
        return hit[0] if hit else None

    def _near(self, key: str, limit: int, by_gram: dict) -> list:
        grams = _grams(key)
        counts = Counter()
        for g in set(grams):
            for cand in by_gram.get(g, ()):
                counts[cand] += 1
        need = max(1, len(set(grams)) - 4 * limit)       # two swapped letters change four trigrams
        out = []
        for cand, n in counts.items():
            if n >= need and cand != key:
                d = edit_distance(key, cand, limit)
                if d <= limit:
                    out.append((d, cand))
        return out

    def near(self, key: str, limit: int | None = None) -> list:
        """Names within a few edits of `key`: [(edits, name)], closest and most used first."""
        limit = allowed_edits(key) if limit is None else limit
        if limit <= 0:
            return []
        found = self._near(key, limit, self.by_gram)
        found.sort(key=lambda dc: (dc[0], -self.names[dc[1]][1], dc[1]))
        return [(d, self.names[k][0]) for d, k in found[:5]]

    def near_term(self, word: str) -> str | None:
        """The one word used in this code that `word` is a slip for, if there is exactly one."""
        limit = 1 if len(word) < 11 else 2          # two slips only in a long word: "complicated" is not "compliant"
        found = sorted(dc for dc in self._near(word, limit, self.term_by_gram) if dc[1][0] == word[0])
        if not found:
            return None
        if len(found) > 1 and found[1][0] == found[0][0]:
            return None                       # two equally close words: not a clear slip
        return found[0][1]

    def knows(self, word: str) -> bool:
        low = word.lower()
        return low in self.terms or stem(low) in self.terms or low in self.names


def table_for(idx) -> NameTable:
    """The name table of an index, rebuilt when its symbols change."""
    stamp = tuple(idx.conn().execute("SELECT count(*), coalesce(max(id), 0) FROM symbols").fetchone())
    cached = getattr(idx, "_name_table", None)
    if cached is None or cached[0] != stamp:
        cached = (stamp, NameTable(idx))
        idx._name_table = cached
    return cached[1]


def fix_cue_words(question: str) -> str:
    """The question with misspelt question words put right ("who usess" -> "who uses"). Used only
    to decide what kind of question it is; names are matched against the original text."""
    def fix(m):
        w = m.group(0)
        low = w.lower()
        if len(low) < 4 or low in CUES or low in STOPWORDS or low in COMMON or not low.isalpha():
            return w
        limit = 1 if len(low) < 8 else 2
        close = sorted((edit_distance(low, cue, limit), cue) for cue in CUES if abs(len(cue) - len(low)) <= limit)
        close = [(d, cue) for d, cue in close if d <= limit]
        if close and (len(close) == 1 or close[0][0] < close[1][0] or close[0][1][:4] == close[1][1][:4]):
            return close[0][1]
        return w
    return re.sub(r"[A-Za-z]+", fix, question)


class Reading:
    """What the rules made of a question's wording."""

    def __init__(self):
        self.names: list = []        # (written, name in code, how) — how is "spelling" or "typo"
        self.words: dict = {}        # misspelt ordinary word -> the word the code uses
        self.also: dict = {}         # name in code -> other names that were equally close


def read_names(engine, question: str, repo: str | None = None, skip=()) -> Reading:
    """Names the question means but does not spell the way the code does."""
    out = Reading()
    tables = [table_for(i) for i in engine._select(repo)]
    if not tables:
        return out
    skip = {s.lower() for s in skip}
    tokens = [(m.group(0), m.start(), m.end()) for m in re.finditer(r"`[^`\n]{1,60}`|[A-Za-z0-9$]+", question[:6000])]
    tokens = [(t.strip("`"), a, b, t.startswith("`")) for t, a, b in tokens]
    used = [False] * len(tokens)
    taken: set = set()

    def exact(key):
        for t in tables:
            name = t.exact(key)
            if name:
                return name
        return None

    def near(key, limit=None):
        best = []
        for t in tables:
            best += t.near(key, limit)
        best.sort(key=lambda dn: dn[0])
        return best

    def known(word):
        return any(t.knows(word) for t in tables)

    def take(i, n, name, how, others=()):
        written = question[tokens[i][1]:tokens[i + n - 1][2]].strip("`")
        if name.lower() in taken or name.lower() in skip:
            return
        taken.add(name.lower())
        for j in range(i, i + n):
            used[j] = True
        out.names.append((written, name, how, tokens[i][1]))
        if others:
            out.also[name] = list(others)[:2]

    def adjacent(i, n):
        """Words i..i+n-1 with nothing but spaces, dashes or underscores between them."""
        return all(re.fullmatch(r"[\s_\-]*", question[tokens[j][2]:tokens[j + 1][1]]) for j in range(i, i + n - 1))

    # 1. a name written as separate words, with dashes or underscores ("create store"), and the same
    #    with a slip in it ("creat store"). Longer runs first: "get frame to unwrap" is not `getFrame`.
    for n in (7, 6, 5, 4, 3, 2):
        for i in range(len(tokens) - n + 1):
            if any(used[i:i + n]) or not adjacent(i, n):
                continue
            words = [tokens[j][0] for j in range(i, i + n)]
            if all(w.lower() in STOPWORDS for w in words):
                continue
            key = norm_key("".join(words))
            name = exact(key) if len(key) >= 6 else None
            if name:
                # "where is trpc error response": `isTRPCErrorResponse` exists, but so does the name without "is"
                inner = n > 2 and words[0].lower() in STOPWORDS and exact(norm_key("".join(words[1:])))
                if name.lower() != words[0].lower() and not inner:
                    take(i, n, name, "spelling")
                continue
            if len(key) < 8 or all(w.lower() in STOPWORDS or w.lower() in COMMON for w in words):
                continue
            close = near(key, 1 if len(key) < 12 else 2)
            # only a name that really is made of several words, so two ordinary words are left alone
            close = [(d, nm) for d, nm in close if len(split_identifier(nm)) >= 2]
            # the slip must be in a real word: "is memory" is not `inMemory`
            small = [w.lower() for w in words if w.lower() in STOPWORDS]
            close = [(d, nm) for d, nm in close if all(w in split_identifier(nm) for w in small)]
            if close and (len(close) == 1 or close[0][0] < close[1][0] or n >= 3):
                take(i, n, close[0][1], "typo", [nm for d, nm in close[1:] if d == close[0][0]])
    # 3. one word with a slip in it
    for i, (tok, _a, _b, ticked) in enumerate(tokens):
        low = tok.lower()
        if used[i] or low in skip or low in STOPWORDS or len(low) < 5:
            continue
        if low in CUES or fix_cue_words(low) != low:        # "chnage" is "change", not a symbol called change
            continue
        key = norm_key(tok)
        if exact(key):
            continue
        looks_code = ticked or bool(re.search(r"[a-z][A-Z]|_|\d|^[A-Z][a-z]+[A-Z]", tok))
        if not looks_code and (low in COMMON or known(low) or len(low) < 6):
            continue
        close = near(key)
        if not looks_code:
            close = [(d, nm) for d, nm in close if d <= 1 or len(key) >= 10]
        if close and (len(close) == 1 or close[0][0] < close[1][0] or looks_code):
            take(i, 1, close[0][1], "typo", [nm for d, nm in close[1:] if d == close[0][0]])
    # 4. an ordinary word with a slip in it, where the code uses the right word ("equtlity" -> "equality")
    for i, (tok, _a, _b, ticked) in enumerate(tokens):
        low = tok.lower()
        if used[i] or ticked or not low.isalpha() or len(low) < 6 or low in STOPWORDS or low in COMMON or known(low):
            continue
        fixed = next((f for f in (t.near_term(stem(low)) or t.near_term(low) for t in tables) if f), None)
        if not fixed or fixed == stem(low) or low in CUES or fix_cue_words(low) != low:
            continue
        same_start = len(os.path.commonprefix([low, fixed]))
        if same_start >= len(low) - 2:          # "managed" / "manager": another form of the word, not a slip
            continue
        out.words[tok] = fixed
    out.names.sort(key=lambda t: t[3])
    return out
