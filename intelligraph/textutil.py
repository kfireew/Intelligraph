"""Small text helpers shared by the scanner, the index and the renderers."""

from __future__ import annotations

import re

_CAMEL_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z0-9])|[A-Z]?[a-z0-9]+|[A-Z]+|[0-9]+")
_WORD_RE = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*|[0-9]+")

# Words that carry no retrieval signal in a natural-language question.
STOPWORDS = frozenset("""
a an and are as at be been but by can could did do does doing done for from get gets
had has have how i if in into is it its me my of on or our should so some than that the
their them then there these they this those to up us use used uses using was we were
what when where which who why will with would you your all any each about after before
work works working happen happens show tell explain describe find list give look
please want need code file files function functions method methods class classes
symbol symbols implement implemented implementation defined define definition located
""".split())


def split_identifier(name: str) -> list[str]:
    """`getUserByID` -> [get, user, by, id]; `snake_case` -> [snake, case]."""
    out = []
    for part in re.split(r"[^A-Za-z0-9]+", name):
        if not part:
            continue
        out.extend(m.group(0).lower() for m in _CAMEL_RE.finditer(part))
    return out


def stem(word: str) -> str:
    """Very light stemmer: enough to match `stores`/`store`, `parsing`/`parse`."""
    w = word.lower()
    if len(w) <= 3:
        return w
    for suffix, repl in (("ies", "y"), ("sses", "ss"), ("ing", ""), ("ers", "er"),
                         ("ed", ""), ("es", "e"), ("s", "")):
        if w.endswith(suffix) and len(w) - len(suffix) >= 3:
            if suffix == "s" and w.endswith("ss"):
                return w
            w = w[: len(w) - len(suffix)] + repl
            break
    # parse/parsing, store/stored: drop a trailing "e" so both forms agree
    if len(w) > 4 and w.endswith("e"):
        w = w[:-1]
    return w


def terms_of(text: str) -> list[str]:
    """Stemmed search terms of an identifier, path or sentence (duplicates kept)."""
    out = []
    for word in _WORD_RE.findall(text):
        for part in split_identifier(word):
            if len(part) >= 2 or part.isdigit():
                out.append(stem(part))
    return out


def query_terms(text: str) -> list[str]:
    """Search terms of a user query, stopwords removed, order preserved, unique."""
    seen, out = set(), []
    for word in _WORD_RE.findall(text):
        parts = split_identifier(word)
        for part in parts:
            if part in STOPWORDS or (len(part) < 2 and not part.isdigit()):
                continue
            s = stem(part)
            if s not in seen:
                seen.add(s)
                out.append(s)
    return out


def identifiers_in(text: str) -> list[str]:
    """Code-looking tokens in a question: camelCase, snake_case, dotted, CONSTANT."""
    out, seen = [], set()
    for m in re.finditer(r"[A-Za-z_$][A-Za-z0-9_$]*(?:\.[A-Za-z_$][A-Za-z0-9_$]*)*", text):
        tok = m.group(0)
        base = tok.split(".")[-1]
        looks_code = (
            "_" in tok or "." in tok or "$" in tok
            or re.search(r"[a-z][A-Z]", tok) is not None
            or (tok.isupper() and len(tok) >= 3)
            or (tok[0].isupper() and tok.lower() not in STOPWORDS and not _sentence_start(text, m.start()))
        )
        if looks_code and base.lower() not in STOPWORDS and tok not in seen:
            seen.add(tok)
            out.append(tok)
    return out


def _sentence_start(text: str, pos: int) -> bool:
    before = text[:pos].rstrip()
    return not before or before[-1] in ".?!:\n"


def est_tokens(text: str) -> int:
    """Conservative token estimate for mixed prose/code (≈3.3 chars per token)."""
    return (len(text) * 10 + 32) // 33


def clip(text: str, width: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= width else text[: max(1, width - 1)].rstrip() + "…"


def norm_path(path: str) -> str:
    return path.replace("\\", "/")


# Words programmers use for the same thing. A question says "tiny", the code says "small": a search
# for one also finds the other, at a lower weight. Kept to everyday programming vocabulary on
# purpose - project words are found by their own names.
_SYNONYM_GROUPS = """
small tiny little mini minimal
big large huge
remove delete drop discard erase destroy
create make build construct generate
get fetch load retrieve
save store persist write
remember persist
show render display draw paint
check validate verify ensure
start begin init initialize launch boot
stop end finish terminate close
error failure exception fault
change update modify edit mutate
find search lookup query
send emit dispatch publish
receive listen subscribe
login signin auth authenticate
logout signout
config configuration settings options preferences
copy clone duplicate
convert transform
picture image photo
folder directory dir
callback handler listener
param parameter argument arg
user account member
wait delay sleep
choose select pick
combine merge join concat
split divide separate
compare equal diff
limit max maximum cap
min minimum
keep retain preserve
hidden invisible
speed fast performance perf
"""


def _synonyms() -> dict:
    out: dict = {}
    for line in _SYNONYM_GROUPS.strip().splitlines():
        group = [stem(w) for w in line.split()]
        for w in group:
            out.setdefault(w, set()).update(g for g in group if g != w)
    return {w: tuple(sorted(v)) for w, v in out.items()}


SYNONYMS = _synonyms()
