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

## Trials with Qwen in opencode

The tool is meant for small local models driving opencode, so that is what it is tested with here. What could
be run where this was developed: llama.cpp's OpenAI-compatible server on 4 CPU cores, no GPU.

| | |
|---|---|
| Agent | opencode 1.19.6, `opencode run`, one task per session |
| Model A | **Qwen 3.5 9B**, Q4_K_M GGUF, 16,384-token window, thinking off. Smaller than the 27B models this is built for, so it is the harder test of tool calling. |
| Model B | **Qwen 3.6 27B**, see [below](#qwen-36-27b) for how it was run and what that limits. |
| Repository | excalidraw (911 source files) |
| Tasks | seven navigation questions in [`tasks/excalidraw.json`](tasks/excalidraw.json); expected answers come from the TypeScript language service and were checked by hand |
| Scoring | automatic — every expected file or name must be in the final answer — and every answer was also read |
| Runner | [`agent_trial.py`](agent_trial.py); raw runs with every tool call and answer are in [`results/`](results/) |

Three arms, one run per cell:

- **plain** — opencode's stock agent, no MCP server (grep, glob, read, bash).
- **stock + index** — the stock agent with this MCP server attached.
- **lean + index** — the `lean` agent that `intelligraph init --opencode` writes, with this MCP server.

### Qwen 3.5 9B

Each cell: result · tools the model chose · tokens of tool output it had to read · largest request of the
session in tokens.

| Task | plain | stock + index | lean + index |
|---|---|---|---|
| where is a function defined | right · grep · 837 · 8,164 | right · glob, grep · 590 · 8,836 | right · find · 225 · 4,545 |
| parameter names of a function | right · grep, read · 1,740 · 9,740 | right · find · 498 · 8,693 | right · find · 498 · 4,986 |
| what a function returns in one case | right · grep, read · 1,176 · 8,843 | right · find, show · 834 · 9,158 | right · find, show · 834 · 5,445 |
| files using a function (4) | **wrong** · grep · 81 · 7,239 | right · glob, grep · 2,697 · 12,814 | right · usages · 207 · 4,569 |
| files importing a constant with a common name (5) | **wrong** · grep ×3, bash ×3 · 1,514 · 9,503 | right · usages · 247 · 8,336 | **wrong** · usages · 247 · 4,640 |
| files calling a class method (6) | **wrong** · grep ×2 · 2,610 · 10,816 | right · usages · 252 · 8,387 | right · usages · 252 · 4,712 |
| call sites to update after a signature change (5 files) | right · bash ×2 · 1,604 · 10,093 | **wrong** · glob, grep · 2,508 · 12,528 | right · find, usages · 408 · 4,952 |
| **right** | **4 of 7** | **6 of 7** | **6 of 7** |
| tool output read, per task | 1,366 tok | 1,089 tok | **382 tok** |
| largest request, average / worst | 9,200 / 10,816 | 9,822 / 12,814 | **4,836 / 5,445** |
| time per task on this CPU | 216 s | 185 s | **89 s** |

What the runs show:

- **Qwen calls these tools correctly.** Across both index arms it made 14 calls to `find`, `show` and `usages`.
  None failed and none had to be repeated: argument names were right, method names were passed as
  `Class.method`, and it stopped and answered after one or two results. One call invented a `repo` argument
  from the working directory's name; the server ignores a repository it does not know rather than failing.
- **With the stock agent it does not always choose them.** In 3 of 7 tasks it followed opencode's own
  instructions and examples (glob, then grep) although the index was attached. Those three runs are the
  expensive ones (a `**/*.ts` glob alone is 2,100 tokens) and one of them is wrong. With the lean agent it
  used the index in 7 of 7.
- **The wrong answers from grep are search mistakes, not reasoning mistakes**: grep restricted to `*.ts` in a
  repository whose callers are also in `.tsx` files (three of the four, including the wrong one in the middle
  column), and a search limited to the directory of the definition. `usages` has no such knobs to get wrong.
- **The one wrong answer with the index was a copying mistake**: the model received the five files and listed
  four. Since then `usages` numbers the files (`1.` … `5.`, matching "in 5 files" in its first line). The four
  file-listing tasks were run again with the lean agent and that change: 4 of 4 right
  ([`results/qwen35-9b-opencode-numbered.json`](results/qwen35-9b-opencode-numbered.json)). One run each, so
  this shows the format does no harm; it does not prove it was the cause.
- **Context is the larger saving.** The stock agent's own instructions and tool descriptions are about 7,800
  tokens of every request; the lean agent's are about 3,900. A whole lean session stayed under 5,500 tokens,
  so it fits an 8k window; no stock session did.

What they do not show: these are seven read-only questions on one repository, one run each, at the model's
default temperature — differences of one task are within noise. No task edits code. Times are for CPU
inference, where reading the prompt dominates; on a GPU the gap in seconds will be smaller, the gap in
tokens the same.

### Qwen 3.6 27B

How it was run, and what that limits: the published Q4_K_M GGUF (16.8 GB) does not fit the 16 GB of RAM
available, so it was re-quantized to Q3_K_S (12.1 GB) with llama.cpp. That is a coarser model than the FP8
weights a GPU server runs, so these results are a lower bound on quality rather than a match. CPU only:
about 12 tokens per second reading the prompt and under 2 writing, and the server's prompt cache had to be
turned off to stay inside the memory, so every agent step re-read the whole prompt (about six minutes a step).
For that reason it ran a subset, with the window set to 8,192 tokens.

| Lean agent in opencode, 8k window | result | tools chosen | tool output read | largest request |
|---|---|---|---:|---:|
| where is a function defined | right | find | 175 tok | 4,494 |
| what a function returns in one case | right | find, show | 834 tok | 5,463 |
| call sites to update after a signature change (5 files) | right | usages | 178 tok | 4,716 |

Three of three, four tool calls, none failed, every session inside the 8k window. The stock agent was not
run on this model: its instructions alone (about 7,800 tokens) leave no room in a window of that size.

| Chat, context 8,192 | result | answer |
|---|---|---|
| where is X defined and what does it check | right | 57 words |
| what would break if I change X's signature | right | 59 words, every call site with its line |
| follow-up "and where is it used?" | right | 31 words, six locations |
| a function that does not exist | right: says it does not exist | 34 words |

Raw runs: [`results/qwen36-27b-opencode.json`](results/qwen36-27b-opencode.json),
[`results/qwen36-27b-chat.json`](results/qwen36-27b-chat.json). Qwen 3.8 was not run.

## Chat and documentation with Qwen

**Chat** — ten questions about excalidraw with known answers ([`questions/excalidraw.json`](questions/excalidraw.json),
run with [`chat_eval.py`](chat_eval.py)), Qwen 3.5 9B, context set to 8,192:

| | |
|---|---|
| answers containing every expected fact | 10 of 10 (all ten also read by hand: correct, answer first, real `path:line` citations) |
| answer length | median 62 words, longest 114 |
| largest request (prompt + answer) | 1,842 tokens |
| time per question on this CPU | 70 s |

The set has a definition lookup, a parameter list, a read-the-code question, "which files use X", "what breaks
if I change X", a follow-up that only says "it", a question in plain words, an overview, and two traps: a
function that does not exist and a database the project does not use. Both traps were answered with "it does
not exist in this repository" — the evidence the model is sent now starts with a `NOT FOUND` line in that
case instead of the nearest look-alikes. Answers are in [`results/qwen35-9b-chat.json`](results/qwen35-9b-chat.json).

**Documentation** — `intelligraph docs --write` on zustand (4 modules), Qwen 3.5 9B, context 8,192:

| | Qwen 3.5 9B | Qwen 3.6 27B (Q3_K_S, first 2 modules) |
|---|---|---|
| requests | 9 (purpose + API lines per module, then the overview), about 6 minutes on this CPU | 5, about 11 minutes |
| statements removed by the check | 0 | 0 |
| read by hand | module purposes, "How it works" bullets and 14 API one-liners match the code; one bullet is loosely worded ("the most exported utility" for the most used one) | matches the code; one API line is imprecise: `combine` is described as merging "multiple state creators", it merges an initial state object with one creator |

The first run on the 9B model was worse, and what it exposed is fixed: it copied a placeholder from the
prompt, so every API line was discarded; ordinary words such as "DevTools" and "JavaScript" were taken for
unknown code names, which threw away two correct purposes; and without knowing what the project is, it
described zustand's middleware as being "for a Redux store". Each of these reply shapes is now a unit test.

Keeping the pages current, 9B: after adding one function to one file, `docs --check` exited 1 and named the
module; the next `docs --write` made 3 requests (that module's two, and the overview), reused the other three
modules unchanged, and the new function appeared on its page with a correct description.

The pages as written: [`results/qwen35-9b-docs/`](results/qwen35-9b-docs/README.md),
[`results/qwen36-27b-docs/`](results/qwen36-27b-docs/README.md).

**In the pod's UI** — the same chat was also driven in a browser (Chromium) with Qwen 3.5 9B answering: a
question, then a follow-up that only says "it". That found a fault the scripted evaluation could not: the UI
sent every follow-up without the conversation, so "it" could not be resolved. Fixed, and the follow-up now
answers about the right function.

## Messy and hostile questions

The ten chat questions above are written the way a careful person writes. People do not ask like that: they
split names into words, drop the capitals, mistype, ramble, paste logs, and - being programmers - try to break
the thing. This section measures that. It has three parts, because three different things can go wrong.

### 1. Is the right code found, however the name is typed? (no model)

[`chat_robustness.py`](chat_robustness.py) takes exported symbols from a repository, writes each name seven
ways inside sloppy questions ("wat breaks if i chnage {name}??", "{name} callers?", "wher is {name} definde"),
and checks which symbol the evidence is about and what kind of question it was taken for. 2,324 questions over
zustand, excalidraw, tRPC and Flask (up to 120 symbols each), before and after this work:

| how the name was typed | questions | right symbol listed first: before | after | right kind of question: before | after |
|---|---:|---:|---:|---:|---:|
| exact (`createStore`) | 338 | 100% | 100% | 67% | 100% |
| lower case (`createstore`) | 338 | 97% | 100% | 67% | 100% |
| one typo (`creatStore`) | 338 | 0% | 100% | 62% | 100% |
| lower case + typo (`craetestore`) | 338 | 0% | 99% | 69% | 100% |
| split into words (`create store`) | 324 | 54% | 99% | 69% | 100% |
| with dashes (`create-store`) | 324 | 53% | 99% | 69% | 100% |
| split + typo (`creat store`) | 324 | 30% | 98% | 70% | 100% |

About 10 ms per question. 200 ordinary sentences that name no code ("why is everything so slow today") were
also run: none had a word "corrected" into a symbol.

**Those wordings are the ones the matching was tuned on**, so the 100% in the last column says little. A second
set of fourteen wordings was written afterwards and not used for tuning ("im about to rename {name}, what do i
have to update", "if {name} goes away what stops compiling", "{name} what is this"; `--held-out`, another
random seed, 2,327 questions):

| | held-out wordings |
|---|---:|
| right symbol listed first | 99% (97-100% by row) |
| right kind of question, by the rules alone | 80% |
| handed to the model because the rules were unsure | 24% |
| wrong and not handed over | 7 of 2,327 (0.3%) |

Name matching carries over. Judging the kind of question by rules does not - 80% on phrasing nobody listed -
which is why the rules are only allowed to decide when the wording is unambiguous. Any word about changing,
removing or depending that no usage pattern recognises makes the reading a guess, and a guess goes to the
model. The first version of that test found the rules *sure and wrong* on three of the seven unseen usage
wordings; after the change, what is left wrong without being handed over is 0.3%.

### 2. Does a small model read the handed-over questions correctly?

The same script with `--url/--model` sends the handed-over questions through the chat's reading step (one
call, about 80 answer tokens) and checks the evidence that results. Qwen 3.5 9B, 40 of the held-out questions
from excalidraw and 40 from tRPC:

| | excalidraw | tRPC |
|---|---:|---:|
| right kind of question | 39 of 40 | 39 of 40 |
| right symbol listed first | 39 of 40 | 39 of 40 |
| time per reading on this CPU | 7.1 s | 7.3 s |

Three of the four misses were "if {name} goes away what stops compiling" read as a question about the name
itself. The fourth was a typo the model corrected rightly while the code then threw the correction away; that
is fixed (a correction close to what was typed is used, and stated).

### 3. Whole answers, typed badly on purpose

MESSY_RESULTS

### What this does not cover

- A vague question only works when the search finds the code. Everyday synonyms are covered (tiny/small,
  make/create, remove/delete, about 35 groups); project jargon that differs from the code's words is not, and
  that is the one place an embedding model would add something the index and the chat model do not have.
- Typos are matched up to two slips in a name (three when the model proposes the correction). Short names
  (under five letters) are not corrected at all: too many of them are one letter apart.
- A name one slip away from two different symbols is a coin toss; the other candidate is named in the note
  at the top of the answer ("also close: ...") so the reader can see it.
- The reading call costs about 7 s on this CPU for the questions that need it (a tenth to a quarter of them).
- Hebrew was tried once (question 13 of the set) and worked; no other language was.
- All of it was measured on Qwen 3.5 9B, with a subset on Qwen 3.6 27B; not on Qwen 3.8.

## Repeat it on your own server

The results above come from quantised models on a CPU. To see what your own model does, point the same two
scripts at your server (any OpenAI-compatible URL). The full agent trial is 21 short opencode sessions; on a
GPU that is minutes.

```bash
git clone https://github.com/excalidraw/excalidraw && git -C excalidraw checkout c2afe49b0c37eef1983e65fc6a4a15d873a1fd0c
# opencode must be installed (1.19.6 was used here); or pass --opencode /path/to/opencode

python bench/agent_trial.py --repo excalidraw --tasks bench/tasks/excalidraw.json \
    --url http://your-llm-host/v1 --model your-model-name --context 16384 \
    --arms plain,intelligraph,lean --home /tmp/trial-home --out trial-out

python bench/chat_eval.py --repo excalidraw --questions bench/questions/excalidraw.json \
    --url http://your-llm-host/v1 --model your-model-name --context 8192 --out chat-out.jsonl
```

`--context` is the model's window; opencode is told that limit, so a session that outgrows it fails the way it
would in daily use. Pass `--home /some/empty/dir` so your own opencode settings are not mixed in (that is how
the runs above were made). Edits are denied in the configuration the trial uses, so the checkout is not changed. The expected answers belong to that excalidraw commit; for your own
repository write a task file in the same shape (`prompt`, and `files` or `must_contain`).

## Earlier trials with a stronger model

Before a Qwen model could be run, subagents on a small general-purpose model (**not Qwen**, and a stronger
tool user) were given navigation tasks on excalidraw and trpc, with and without the index. They are kept
because the first one found a real gap.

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

- The exact models and serving stack this was built for: Qwen 3.6 / 3.8 27B at full precision (FP8) on vLLM
  with a GPU. What was run is described above; quantisation and the chat template can change tool-calling
  behaviour.
- Tasks that edit code, long multi-turn sessions, and more than one run per task.
- Languages other than TypeScript/JavaScript against an oracle. Python scanning has unit tests only; other
  languages depend on the code-review-graph layer.
- Repositories larger than about 1,600 source files.
