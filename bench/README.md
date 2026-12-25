# Benchmark

What is measured, how, what came out, and what was not tested.

## Method

**Ground truth comes from the TypeScript compiler, not from this project.** `refs_oracle.js` loads a repository
into the TypeScript language service, samples exported symbols at random (fixed seed) and records every line
the compiler's "find all references" reports for each. With `ORACLE_MEMBERS=1` it samples class methods instead.
It reads the files git tracks, resolves each file's imports with the nearest `tsconfig.json` (path aliases
differ per package) and falls back to the root `paths` for workspace packages.

The compiler is a strict judge but not a perfect one here: the repositories are loaded without `node_modules`,
so a value that passes through a third-party type (a React context, say) is `any` to it and uses reached that
way are not counted. Some of what the tables below call imprecision is the tool being right; one such case is
described under the second trial.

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
| excalidraw · 911 files · 200 symbols | new | 100% | 323 tok | 157 tok | 0.996 | 0.985 | 11 ms |
| | baseline | 100% | 6,535 tok | 809 tok | 1.000 | 0.770 | 20 ms |
| | old (60) | 80% | 3,415 tok | 939 tok | 0.436 | 0.133 | 544 ms |
| trpc · 1,608 files · 200 symbols | new | 100% | 253 tok | 134 tok | 0.997 | 0.939 | 10 ms |
| | baseline | 100% | 2,245 tok | 3,335 tok | 1.000 | 0.144 | 18 ms |
| | old (60) | 52% | 1,298 tok | 961 tok | 0.574 | 0.072 | 289 ms |
| zustand · 58 files · 33 symbols | new | 100% | 168 tok | 127 tok | 1.000 | 0.912 | 2 ms |
| | baseline | 100% | 1,849 tok | 1,043 tok | 1.000 | 0.599 | 3 ms |
| | old | 36% | 1,566 tok | 946 tok | 1.000 | 0.054 | 36 ms |

Line by line (`eval_refs.py`, tests included):

| Repository | new: precision / recall | grep: precision / recall | File set identical to the compiler's |
|---|---:|---:|---:|
| excalidraw | 0.984 / 0.999 | 0.712 / 1.000 | 194 of 200 symbols |
| trpc | 0.964 / 0.997 | 0.097 / 0.983 | 191 of 200 |
| zustand | 0.972 / 0.994 | 0.682 / 1.000 | 29 of 33 |

Reading these:

- **Reading a symbol costs 9–20× less** than reading its file, because `show` returns the symbol's lines only.
- **A usage list costs 5–25× less than grep and is far more precise**, most of all for common names: in trpc
  more than 8 of every 10 files grep reports for a name do not use that symbol.
- **Recall is at grep's level** for these symbols — the index is not buying precision by missing uses.
- The "extra" lines that remain are mostly deliberate: for a constant, `usages` also lists uses of the types
  derived from it (`keyof typeof X`), and says so in its output; the rest are textual uses of the name in files
  that import it.
- In trpc many names are defined once per example app (`AppRouter` about fifty times). `find` shows eight in
  full and lists the other locations on one line, which is why it costs 330 tokens there against grep's 3,300.
- The old tools found the definition 36–80% of the time and returned mostly unrelated files.

Index build time from nothing: excalidraw 5 s, trpc 3–4.5 s, zustand 0.1 s. After that only changed files are
rescanned.

## Results: class methods (the weak spot)

Methods are matched by name and receiver, not by type — there is no type checker here.

| Repository | Approach | Usages | File recall | File precision |
|---|---|---:|---:|---:|
| excalidraw · 150 methods | new | 156 tok | 0.928 | 0.923 |
| | baseline | 3,990 tok | 1.000 | 0.069 |
| | old (40) | 1,046 tok | 0.606 | 0.035 |
| trpc · 92 methods | new | 169 tok | 0.530 | 0.766 |
| | baseline | 9,914 tok | 1.000 | 0.072 |
| | old (40) | 1,042 tok | 0.283 | 0.049 |

(The benchmark hides test files, as the tool does by default. With tests included, `eval_refs.py` gives
recall / precision of 0.941 / 0.935 for excalidraw and 0.741 / 0.851 for trpc; a method `usages` call takes
about 0.2 s.)

So for methods the index is cheap and mostly right on an application codebase, and **misses a quarter to a half
of the calling files on trpc**. What it misses there needs a type checker: calls through typed proxy clients
(`client.post.byId.query()`), methods named like built-ins (`then`, `catch` on a promise-like class), and calls
at the end of fluent chains (`initTRPC.context<…>().create()`). When a method name is shared by several classes
or by built-in types, the tool lists only the calls it can tie to the class and says how many other files it
did not list; treat a method's usage list as a strong lead, and grep before a risky change.

## Trials with a model in the loop

The numbers above are per tool result. To see whether a model actually does better with the tools, subagents
were given navigation tasks on excalidraw and trpc, with and without the index. The model was a small, fast
general-purpose one, **not Qwen** — no Qwen endpoint was reachable from where this was developed — and it is
a stronger tool user than a 27B model is likely to be.

### First trial (before the method work): four tasks, grep-only against index-only

| Task | grep arm | index arm |
|---|---|---|
| files using a type (5 expected) | correct, 2 tool calls | correct, 3 tool calls |
| which of several same-named functions is used where (7) | correct, 3 calls | correct, 5 calls |
| callers of a function and its caller (11 + 1) | correct, 2 calls | correct, 4 calls |
| callers of a class method (5) | correct, 5–6 calls | **wrong: found 2 of 5** |

The index arm lost one task outright. `usages` missed callers that reach the method through a property chain
(`this.app.scene.method()`) from files that never import the class. That was a real gap; it is the reason the
method resolution above exists, and the oracle was extended to methods to keep measuring it.

### Second trial (final code): six tasks, grep-only against index + grep

The way the tool is meant to be used: the index first, grep still allowed. Tasks were drawn at random from the
oracle samples among symbols where grep is noisy (the name appears in at least three times as many files as use
the symbol), plus one read-a-function task. Every command went through a wrapper that logged the size of its
output, so "tool output" below is what the model had to read. One run per cell.

| Task | grep arm: result · calls · tool output | index arm: result · calls · tool output |
|---|---|---|
| files using a function named `share` (trpc, 4) | correct · 3 · 2,681 tok | correct · 4 · 3,354 tok |
| files using an exported object named `rough` (excalidraw, 7) | correct · 1 · 1,867 tok | correct · 3 · 2,036 tok |
| callers of `AppViewport.translate` (excalidraw, 7) | correct · 2 · 6,318 tok | correct · 3 · 2,446 tok |
| callers of `TRPCUntypedClient.subscription` (trpc, 4) | correct · 5+ · 12,620+ tok | correct · 4 · 8,856 tok |
| callers of `AppCursor.set` (excalidraw, 7) | correct · 5 · 5,745 tok | correct · 3 · 1,415 tok |
| find a function, its parameters, a callee and its callers | correct · 3 · 830 tok | correct · 4 · 1,038 tok |
| **total** | **6 of 6 · 30,061+ tok** | **6 of 6 · 19,145 tok** |

("+": that run issued some searches outside the wrapper, so its output is under-counted.)

What this showed, plainly:

- **No difference in correctness.** A model this capable gets these right either way.
- **Tool output read by the model was about a third lower with the index** (19.1k against 30.1k tokens), and the
  gain is uneven: 2.5–4× on method lookups with common names, nothing on lookups where one grep already
  gives a short answer. With the index the model still ran a grep to double-check in most runs.
- **Whole-session tokens were about 5% lower** (389k against 409k over the six runs). Each run carries roughly
  60k tokens of harness overhead that no tool changes; opencode with a small model has far less overhead, so the
  share should be larger there, but that is an inference, not a measurement.
- On the `subscription` task both arms disagreed with the compiler in the same way and were right: they listed
  a file whose call goes through a React context, which the compiler (loaded without `node_modules`) types as
  `any`, and left out a `typeof X.prototype.subscription` type reference because it is not a call.
- The runs also showed the model calling `usages` right after `show` just to get two file names; `show` now
  names the using files itself when there are four or fewer.

Where the per-result savings should matter most is where these trials did not go: models with a small context
window and weaker search habits, long sessions, and large files, where one 6,000-token file read displaces
everything else. That is a hypothesis until it is measured with the models it was built for.

## Not tested

- Qwen or any other ~27B model, in opencode or otherwise.
- Any real LLM endpoint for chat: the chat pipeline is tested against a stand-in HTTP server that checks the
  request and returns canned text. Prompt size and structure are verified; answer quality is not.
- Languages other than TypeScript/JavaScript against an oracle. Python scanning has unit tests only; other
  languages depend on the code-review-graph layer.
- Repositories larger than about 1,600 source files.
