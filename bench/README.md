# Benchmark

What is measured, how, what came out, and what was not tested.

## Method

**Ground truth comes from the TypeScript compiler, not from this project.** `refs_oracle.js` loads a repository
into the TypeScript language service, samples exported symbols at random (fixed seed) and records every line
the compiler's "find all references" reports for each. With `ORACLE_MEMBERS=1` it samples class methods instead.

`run_benchmark.py` then asks three approaches the same three questions about every sampled symbol:

| Approach | What it does |
|---|---|
| **new** | this package: `find`, `show`, `usages` |
| **baseline** | no index: `grep -rnw <name>` and reading the defining file (first 2,000 lines) |
| **old** | the MCP tools this repository shipped before the rewrite (`search`, `node`, `impact`), run from that commit |

| Task | Scored as |
|---|---|
| locate | is the definition's file and line in the output |
| read | tokens needed to put the symbol's source in front of the model |
| usages | the set of files reported, against the compiler's set (precision / recall), and the tokens it cost |

`eval_refs.py` repeats the usages comparison line by line, tests included.

Tokens are estimated at 3.3 characters per token; the ratio between approaches does not depend on that constant.
The old tools are slow, so they were run on a 40–60 symbol subset of each sample.

```bash
node bench/refs_oracle.js <repo> 200 11 oracle.json
python bench/run_benchmark.py --repo <repo> --oracle oracle.json --out result.json
python bench/eval_refs.py --repo <repo> --oracle oracle.json --worst 20
```

Repositories: [zustand](https://github.com/pmndrs/zustand), [excalidraw](https://github.com/excalidraw/excalidraw),
[trpc](https://github.com/trpc/trpc), at their default branches in December 2026. Raw results are in `results/`.

## Results: exported functions, classes, types, constants

| Repository | Approach | Locate | Read | Usages | File recall | File precision | Time / symbol |
|---|---|---:|---:|---:|---:|---:|---:|
| excalidraw · 911 files · 200 symbols | new | 100% | 301 tok | 156 tok | 0.996 | 0.985 | 11 ms |
| | baseline | 100% | 6,535 tok | 809 tok | 1.000 | 0.770 | 19 ms |
| | old (60) | 80% | 3,415 tok | 938 tok | 0.436 | 0.133 | 559 ms |
| trpc · 1,608 files · 200 symbols | new | 96.5% | 197 tok | 133 tok | 0.992 | 0.865 | 9 ms |
| | baseline | 100% | 1,940 tok | 2,904 tok | 0.992 | 0.092 | 17 ms |
| | old (60) | 62% | 855 tok | 992 tok | 0.744 | 0.066 | 249 ms |
| zustand · 58 files · 33 symbols | new | 100% | 156 tok | 126 tok | 1.000 | 0.912 | 3 ms |
| | baseline | 100% | 1,849 tok | 1,043 tok | 1.000 | 0.599 | 3 ms |
| | old | 36% | 1,566 tok | 945 tok | 1.000 | 0.054 | 40 ms |

Line by line (`eval_refs.py`, tests included):

| Repository | new: precision / recall | grep: precision / recall | File set identical to the compiler's |
|---|---:|---:|---:|
| excalidraw | 0.984 / 0.999 | 0.712 / 1.000 | 194 of 200 symbols |
| trpc | 0.903 / 0.995 | 0.070 / 0.993 | 163 of 200 |
| zustand | 0.972 / 0.994 | 0.682 / 1.000 | 29 of 33 |

Reading these:

- **Reading a symbol costs 10–20× less** than reading its file, because `show` returns the symbol's lines only.
- **A usage list costs 5–20× less than grep and is far more precise**, most of all for common names: in trpc
  9 of every 10 files grep reports for a name do not use that symbol.
- **Recall is at grep's level** for these symbols — the index is not buying precision by missing uses.
- Most of the "extra" lines in trpc are textual uses of the name in files that import it (a doc comment, a
  string key), which the compiler does not count as references. They are not other symbols.
- The old tools found the definition 36–80% of the time and returned mostly unrelated files.

Index build time from nothing: excalidraw 5.2 s, trpc 3.2 s, zustand 0.1 s. After that only changed files are
rescanned.

## Results: class methods (the weak spot)

Methods are matched by name and receiver, not by type — there is no type checker here.

| Repository | Approach | Usages | File recall | File precision |
|---|---|---:|---:|---:|
| excalidraw · 150 methods | new | 158 tok | 0.928 | 0.878 |
| | baseline | 3,990 tok | 1.000 | 0.069 |
| | old (40) | 1,046 tok | 0.606 | 0.035 |
| trpc · 92 methods | new | 168 tok | 0.497 | 0.675 |
| | baseline | 9,914 tok | 1.000 | 0.070 |
| | old (40) | 1,041 tok | 0.292 | 0.049 |

(The benchmark hides test files, as the tool does by default. With tests included, `eval_refs.py` gives
recall / precision of 0.944 / 0.901 for excalidraw and 0.662 / 0.821 for trpc.)

So for methods the index is cheap and mostly right on an application codebase, and **misses half the calling
files on trpc**. What it misses there: methods named like built-ins (`then`, `catch` on a promise-like class),
calls at the end of fluent chains (`initTRPC.context<…>().create()`), and classes declared in unusual ways.
When a method name is shared by several classes the tool says how many files it did not list rather than
guessing; treat a method's usage list as a strong lead, and grep before a risky change.

## A trial with a model in the loop

The numbers above are per tool result. To see whether a model actually does better with the tools, eight
subagents were given four navigation tasks on excalidraw and trpc: half could use only grep and file reads, half
only the index. The model was a fast general-purpose one, **not Qwen** — no Qwen endpoint was reachable from
where this was developed.

| Task | grep arm | index arm |
|---|---|---|
| files using a type (5 expected) | correct, 2 tool calls | correct, 3 tool calls |
| which of several same-named functions is used where (7) | correct, 3 calls | correct, 5 calls |
| callers of a function and its caller (11 + 1) | correct, 2 calls | correct, 4 calls |
| callers of a class method (5) | correct, 5–6 calls | **wrong: found 2 of 5** |

What this showed, plainly:

- On easy lookups a capable model gets the right answer either way, and total tokens per session were about the
  same in both arms — the session's fixed overhead dwarfed the tool results. The trial does **not** demonstrate
  a session-level saving.
- The index arm lost one task outright. `usages` missed callers that reach the method through a property chain
  (`this.app.scene.method()`) from files that never import the class. That was a real gap; it is the reason the
  method resolution above exists, and the tool now returns all five files for that task. The oracle was extended
  to methods to keep measuring it.

Where the per-result savings should matter most is exactly where this trial did not go: models with a small
context window, long sessions, and large files, where one 6,000-token file read displaces everything else.
That is a hypothesis until it is measured with the models it was built for.

## Not tested

- Qwen or any other ~27B model, in opencode or otherwise.
- Any real LLM endpoint for chat: the chat pipeline is tested against a stand-in HTTP server that checks the
  request and returns canned text. Prompt size and structure are verified; answer quality is not.
- Languages other than TypeScript/JavaScript against an oracle. Python scanning has unit tests only; other
  languages depend on the code-review-graph layer.
- Repositories larger than about 1,600 source files.
