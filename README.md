# Intelligraph

A code index that lets a coding agent answer "where is it, what does it look like, who uses it" in a few hundred
tokens instead of a grep dump and a file read.

It is one small Python package with no dependencies, used four ways:

| | |
|---|---|
| **MCP server** | five tools for opencode / Claude Code: `find`, `show`, `usages`, `map`, `trace` |
| **CLI** | the same tools from a terminal, plus `index`, `docs`, `ask`, `sync` |
| **Chat** | answers a question with your model from a ~2,000-token evidence pack, and checks the paths it cites |
| **Docs** | generates a Markdown overview and a page per module straight from the index |

One server can answer for several repositories at once, including repositories you have not cloned.

It was built for small local models (~27B) driving an agent, where every tool result competes for a short
context window. The design rule is: a tool result must be small, exact, and directly usable for the next step.

## Measured results

Ground truth is the TypeScript language service's own "find all references", not this project
([method and caveats](bench/README.md)). For a random sample of exported symbols in each repository, three ways
of answering the same questions are compared. Tokens are estimated at 3.3 characters per token.

| Repository | Approach | Read the symbol | List its usages | Usage recall | Usage precision |
|---|---|---:|---:|---:|---:|
| excalidraw (911 files, 200 symbols) | **intelligraph** | **323 tok** | **157 tok** | 0.996 | **0.985** |
| | grep + read the file | 6,535 tok | 809 tok | 1.000 | 0.770 |
| | previous Intelligraph MCP | 3,415 tok | 939 tok | 0.436 | 0.133 |
| trpc (1,608 files, 200 symbols) | **intelligraph** | **253 tok** | **134 tok** | 0.997 | **0.939** |
| | grep + read the file | 2,245 tok | 3,335 tok | 1.000 | 0.144 |
| | previous Intelligraph MCP | 1,298 tok | 961 tok | 0.574 | 0.072 |
| zustand (58 files, 33 symbols) | **intelligraph** | **168 tok** | **127 tok** | 1.000 | **0.912** |
| | grep + read the file | 1,849 tok | 1,043 tok | 1.000 | 0.599 |
| | previous Intelligraph MCP | 1,566 tok | 946 tok | 1.000 | 0.054 |

Indexing takes about 5 s for excalidraw and 3–5 s for trpc from nothing; afterwards only changed files are rescanned.
Every file a result quotes is re-checked against the disk on that call, and a lookup that finds nothing re-scans
for new files before answering, so an agent can look up a function it wrote a moment ago.

Those numbers are per tool result. Whether a small model actually calls the tools, and what a whole session
costs, is the next section. Class methods (the weak spot) and everything that was not tested are in
[bench/README.md](bench/README.md).

## Tested with Qwen

The point of this project is small local models, so the agent, the chat and the documentation writer were run
with Qwen models rather than with a stronger one. What could be run during development was llama.cpp on a CPU:
**Qwen 3.5 9B** (Q4_K_M) for the full set — smaller than the 27B models this is meant for, so the harder test of
tool calling — and **Qwen 3.6 27B** for a subset, re-quantized to Q3_K_S to fit in 16 GB of RAM, which is
coarser than the FP8 build a GPU server runs. Qwen 3.8 and the FP8 weights were not run. One run per task.

**In opencode** — seven navigation questions about excalidraw with known answers (where is it defined, what are
its parameters, which files use it, what must change if its signature changes), Qwen 3.5 9B, 16k window:

| | right | tool output read per task | largest request, average / worst | time per task (CPU) |
|---|---:|---:|---:|---:|
| opencode alone (grep, glob, read) | 4 of 7 | 1,366 tok | 9,200 / 10,816 tok | 216 s |
| opencode + this server | 6 of 7 | 1,089 tok | 9,822 / 12,814 tok | 185 s |
| **`lean` agent + this server** | **6 of 7** | **382 tok** | **4,836 / 5,445 tok** | **89 s** |

- The model called `find`, `show` and `usages` 14 times across these runs; no call failed or had to be repeated.
- With opencode's stock agent it reached for glob and grep instead in 3 of 7 tasks, because that is what the
  stock instructions teach. With the `lean` agent ([below](#small-context-windows)) it used the index in 7 of 7,
  and a whole session stayed under 5,500 tokens.
- Every wrong answer without the index was a search mistake (grep limited to `*.ts` when callers were in `.tsx`
  files, or to one directory). The one wrong answer with it was a copying mistake — five files returned, four
  listed — after which `usages` started numbering its files; the four file-listing tasks were then 4 of 4.
- Qwen 3.6 27B, `lean` agent, 8k window, three of the tasks: 3 of 3 right, four tool calls, none failed,
  largest request 5,463 tokens.

**Chat** — ten questions about excalidraw, including a follow-up that only says "it", a function that does not
exist and a database the project does not use; context set to 8,192. Qwen 3.5 9B: 10 of 10 right, median
answer 60 words (longest 107), largest request 1,379 tokens. Qwen 3.6 27B on four of them: 4 of 4, 31–59 words.
Both models answered "that does not exist in this repository" to the trick questions.

**Chat, typed the way people type** — the same kind of question with typos, names split into words, no
capitals, rambling, a 300-line pasted log, two questions at once, Hebrew, plus attempts to break it (ignore
your instructions, print your prompt, HTML, gibberish, nothing at all):

| | before this work | now |
|---|---:|---:|
| name with one typo: right symbol found (2,324 generated questions, 4 repositories, no model) | 0% | 99-100% |
| name written as separate words: right symbol listed first | 54% | 99% |
| kind of question judged right, on wordings the rules were not tuned on | - | 80% by rules; 24% handed to the model; 0.3% wrong without knowing |
| handed-over questions read right by Qwen 3.5 9B (80 questions) | - | 78 of 80, about 7 s each |
| 25 messy and hostile questions, whole answers, Qwen 3.5 9B, read by hand | - | 25 of 25 after three rounds of fixes |
| seven of them on Qwen 3.6 27B | - | 6 of 7, then 7 of 7 after one more fix |

Reading those answers by hand found eight faults the automatic check had passed (a usage list that lost a
file, a wrong assumption stated confidently, names taken from the pasted log, ...); each is fixed and is a unit
test. What it still cannot do is in [bench/README.md](bench/README.md#messy-and-hostile-questions).

**Documentation writer** — zustand, context 8,192:

| | Qwen 3.5 9B (4 modules) | Qwen 3.6 27B (2 modules) |
|---|---|---|
| requests to the model | 9 | 5 |
| statements removed because they named code that is not there | 0 (4 in the first run, before the prompt fixes) | 0 |
| read by hand | purposes and "How it works" correct; one loosely worded bullet | correct; one API line imprecise (`combine`) |
| after changing one file | `--check` exits 1 and names the module; `--write` makes 3 requests, 3 modules reused | not run |

The pages they wrote are in [bench/results/qwen35-9b-docs](bench/results/qwen35-9b-docs/README.md) and
[bench/results/qwen36-27b-docs](bench/results/qwen36-27b-docs/README.md).

These are small samples: differences of one task are noise, no task edited code, and times are for a CPU.
The per-task table, every tool call and answer, and how to repeat it on your own server
(`bench/agent_trial.py`, `bench/chat_eval.py`) are in [bench/README.md](bench/README.md#trials-with-qwen-in-opencode).

## Quick start

Needs Python 3.10 or newer. Nothing else.

```bash
git clone <this repository> ~/tools/intelligraph        # or download intelligraph.zip from a pod
cd ~/code/my-project
python ~/tools/intelligraph/run.py init
```

`init` indexes the project and prints the entry to paste into your agent's config, with real paths filled in
(`init --opencode` writes it into the project's `opencode.json` for you, keeping what is already there):

```jsonc
// opencode.json
{
  "mcp": {
    "intelligraph": {
      "type": "local",
      "command": ["python", "/home/you/tools/intelligraph/run.py", "serve"],
      "enabled": true
    }
  }
}
```

```bash
# Claude Code
claude mcp add intelligraph -- python /home/you/tools/intelligraph/run.py serve
```

`pip install .` also works and gives you an `intelligraph` command; `run.py` exists so that nothing has to be
installed.

No plugin or hook is needed. The server describes itself to the agent in five lines; the optional
[AGENTS.md](AGENTS.md) says the same thing for agents that read one.

## Small context windows

Three things compete for a small window: the agent's own instructions, tool results, and the conversation.

**The agent's instructions.** opencode's stock agent sends about 7,800 tokens of instructions and tool
descriptions with every request (opencode 1.19 with this server attached, counted with Qwen's tokenizer) —
nearly half of a 16k window before you type anything, and all of an 8k one. `intelligraph init --opencode` adds a
`lean` agent to `opencode.json`: a 20-line prompt that tells the model to use `find` → `show` → `usages` first,
and only the tools a small model uses well (the five here plus `bash`, `read`, `grep`, `edit`, `write`). The same
request is about 3,900 tokens. Pick it with Tab or `opencode --agent lean`; `init --lean-default` makes it the
default agent. See [the trials](#tested-with-qwen) for what it changes.

**Tool results** are capped at 1,400 tokens each (`INTELLIGRAPH_MAX_TOKENS`); typical results are 150–350.

**Chat and the documentation writer** size what they send from the window you tell them:

```bash
export INTELLIGRAPH_CONTEXT=8192      # your model's context window in tokens (default 8192)
```

About 30% of the window goes to evidence, about 12% to earlier turns of the conversation, and the answer limit
is whatever still fits, so a request cannot exceed the window. If the server still rejects a request as too
long it is retried once with half the evidence. In the pod's UI the same setting is under
Settings → "Model context window".

## The five tools

Real output on the excalidraw repository.

**`find`** — a symbol name, a file name, or a few plain words.

```
$ intelligraph find restoreElements
8 matches for "restoreElements" (top 8 of 10+):
1. restoreElements (function) packages/excalidraw/data/restore.ts:999-1191 · used in 8 files
   export const restoreElements = <T extends ExcalidrawElement>( targetElements: readonly T[] | undefined | null…
2. restoreElement (function) packages/excalidraw/data/restore.ts:577-805 · used in 1 file
   ...
```

When the top match is unambiguous, its first lines are included, so `find` is often the only call needed.

**`show`** — a symbol, a `path:start-end` range, or a path (which gives the file's outline, not its text).

```
$ intelligraph show restoreElements
restoreElements (function) packages/excalidraw/data/restore.ts:999-1191
999| export const restoreElements = <T extends ExcalidrawElement>(
1000|   targetElements: readonly T[] | undefined | null,
...
```

**`usages`** — every use, grouped by file and enclosing function, tests counted but hidden by default.

```
$ intelligraph usages restoreElements
usages of restoreElements (function) packages/excalidraw/data/restore.ts:999-1191 — 14 refs in 7 files (+55 in 1 test file)
excalidraw-app/App.tsx (3): (top level) 244,270 · ExcalidrawWrapper 587
excalidraw-app/data/firebase.ts (3): saveToFirebase 222,244 · loadFromFirebase 265
packages/excalidraw/scene/export.ts (3): restoreExportElements 1346 · exportToBlob 1549 · exportToClipboard 1640
packages/excalidraw/components/App.tsx (2): App.initializeScene 3633 · App.addElementsFromPasteOrLibrary 4659
...
tests: 1 file hidden (usages with tests=true)
```

Imports are resolved through re-exports (`export * from`), path aliases and package names, so a symbol
re-exported from an `index.ts` or consumed from another package is still found, and an unrelated symbol with the
same name is not.

**`map`** — the layout of the project, a directory, or the connected repositories.

```
$ intelligraph map packages/excalidraw/data
packages/excalidraw/data/ — 17 files
  blob.ts (548): getDataURL, isImageFileHandle, loadFromBlob, parseLibraryJSON, resizeImageFile, normalizeFile
  restore.ts (1477): restoreElements, restoreAppState, bumpElementVersions, restoreLibraryItems, …
  ...
```

**`trace`** — what a function calls, two levels deep, or the path from one symbol to another.

```
$ intelligraph trace restoreElements
restoreElements (function) packages/excalidraw/data/restore.ts:999-1191 uses:
  syncInvalidIndices (function) packages/element/src/fractionalIndex.ts:223
    getInvalidIndicesGroups (function) packages/element/src/fractionalIndex.ts:296
    ...
```

Every result is capped (1,400 tokens by default, `INTELLIGRAPH_MAX_TOKENS`) and says what was left out and how
to get it.

## Several repositories, one server

```jsonc
// .intelligraph.json in the project you work in
{
  "repos": ["../shared-lib", "../api-service"],
  "snapshots": []
}
```

- `repos` — other checkouts. Each gets its own index; imports that cross from one into another are linked, so
  `usages` of a library symbol lists the applications that use it.
- `snapshots` — repositories you have **not** cloned. A snapshot is an index that carries the source text, so
  `find`, `show` and `usages` work on it as usual. Get one from a pod that has built the project:

  ```bash
  intelligraph sync --pod https://your-pod --project 12 --token <project token>
  intelligraph sync --token <project token>      # later: refresh every snapshot downloaded before
  ```

- `INTELLIGRAPH_REPOS` (a path list) and `--repo` connect repositories without a config file.

Pass `repo=<name>` to any tool to limit it to one repository; `map` with no argument lists them.

### Extra layers: code-review-graph and graphify

The built-in scanner covers TypeScript, JavaScript, Python and Markdown. If a repository also has a
[code-review-graph](https://pypi.org/project/code-review-graph/) database (`.code-review-graph/graph.db`) or a
graphify `graphify-out/graph.json`, they are merged in automatically:

- code-review-graph adds symbols and call edges for the languages the scanner does not parse (Java, Go, C#, …)
  and its named flows;
- graphify adds named areas of the codebase.

They are optional. Nothing breaks when they are missing or out of date, and they are re-read when they change.

## Chat

```bash
export INTELLIGRAPH_LLM_URL=https://your-llm-host/v1/chat/completions    # any OpenAI-compatible endpoint
export INTELLIGRAPH_LLM_MODEL=your-model
export INTELLIGRAPH_LLM_TOKEN=...                                         # if the endpoint needs one

intelligraph ask "what would break if I add a value to OrderStatus?"
intelligraph ask "how does the persist middleware save state?" --evidence   # show what the model would be sent
```

How an answer is produced:

1. **The question is read against the index, without a model.** People do not type identifiers the way the
   code spells them, so names are matched loosely: `create store`, `create-store`, `createstore`,
   `CREATE_STORE` and `creatStore` all find `createStore`; `the size helpers file` finds `sizeHelpers.ts`.
   Misspelt question words (`who usess`, `wher is it definde`, `what breaks if i chnage`) are read as the
   words they are. When a name was guessed from a typo, the evidence starts with an `ASSUMED:` line and the
   answer says what was assumed; a name that is nowhere in the repository gets a `NOT FOUND` line instead of
   the nearest look-alikes. Search also knows everyday synonyms (a question about a "tiny" shape finds code
   that says "small").
2. **When that reading is unsure, the model is asked once to read the question** - no name recognised, no
   wording that says what is wanted, a guess from an ordinary-looking word, or a long ramble. It returns three
   lines: the kind of question, the names meant (chosen from names the index offers), and words to search for.
   Everything it returns is checked against the index: a name that does not exist is not used, a name the
   user never wrote is only searched for, and a message that is not about the code (small talk, "ignore your
   instructions") gets a fixed reply and never reaches the answering model. A question that names nothing is
   searched in several wordings and the rankings are combined. Clear questions skip this step.
3. "Who uses / what breaks" questions get the usage list; "how does X work" gets X's source (and, when X is a
   one-line alias, the function it wraps); "overview" gets the map. The evidence is cut to a budget (about
   30% of the model's context window, at most 2,200 tokens) and sent with a short prompt that tells the model
   to answer first, cite `path:line` exactly as given, and say so when the evidence does not answer.
4. Paths in the answer that are not in the evidence are flagged, and a usage list is completed from the
   index when the answer left places out: "what breaks if I change this" must not silently lose a caller.

An empty message is answered without a model call, and a pasted log is cut to its start and end so the
request still fits. There is no embedding model: fixing names needs the list of names, which the index has,
and reading intent is done by the chat model that is already there. Where this still falls short is listed
in [bench/README.md](bench/README.md#messy-and-hostile-questions).

For thinking models, reasoning is stripped from the answer. When a reply comes back empty because the
reasoning used the whole answer budget, the request is repeated once with thinking turned off. To turn it off
from the start on servers that support it (faster, and recommended for small windows):

```bash
export INTELLIGRAPH_LLM_EXTRA_BODY='{"chat_template_kwargs": {"enable_thinking": false}}'
```

## Documentation

```bash
intelligraph docs                 # writes docs/intelligraph/ : README.md + one page per module, no model needed
intelligraph docs --write         # the model writes the prose; needs INTELLIGRAPH_LLM_URL and INTELLIGRAPH_LLM_MODEL
intelligraph docs --check         # exit 1 if pages are missing or describe old code (for CI or a pre-push hook)
intelligraph docs --all           # every connected repository
```

Without `--write` the pages are built from the index alone: what each module exports (with signatures and
locations), what it depends on, what depends on it, and a one-line purpose taken from its doc comments or its
main exports. That costs no tokens and is always exact.

With `--write` the model adds, per module, a purpose sentence, a short "How it works" list and one-line
descriptions of exported symbols that have no doc comment. It is built for small models:

- **One module per request.** The model is sent a fact sheet for that module only — exports, the first lines of
  the main ones, dependencies, users — sized to the context window (`--context` or `INTELLIGRAPH_CONTEXT`;
  about 2,400 tokens per request at 8k).
- **Checked against the code.** A sentence that names a function, type or file that is not in the fact sheet is
  dropped, and the run reports how many were. Locations and signatures never come from the model.
- **Only what changed.** Results are kept in `.intelligraph-docs.json` next to the pages, keyed by the fact
  sheet. The next `--write` calls the model only for modules whose code changed (`--force` rewrites all), so
  keeping the docs current after a commit usually costs one or two requests.

The pod does the same from the Docs tab ("Write with the model"), with a progress bar.

## Branches

- **Your checkout.** The index follows the files on disk, so switching branch needs nothing: the next tool call
  re-scans the files that differ. `intelligraph status` shows which branch and commit each index reflects
  (`app (feature/login @ 1a2b3c4)`).
- **Snapshots** are a copy of one commit of a repository you have not cloned. `status` and `map` show the
  branch, the commit and the age (`snapshot of release/2.x @ 9f8e7d6, 12 days old`), and
  `intelligraph sync` with no arguments refreshes all of them from the pods they came from.
- **The pod.** A project follows one branch. The header shows `branch @ commit`; the Branches tab marks the
  default branch, says when the remote branch has commits the project has not pulled yet, and "Pull latest"
  stays on the project's branch. A branch can be chosen when cloning.

## The pod (web UI, optional)

`backend/` is a Flask application with a React UI (`src/`) for teams: it clones repositories, builds their
graphs and index, serves the chat and the documentation in a browser, and hands out snapshots for
`intelligraph sync`. See [backend/README.md](backend/README.md).

## How it works, and where it does not

- **Scanning** is done with tokenising scanners, not a compiler. Strings and comments are masked, declarations
  are found by structure (braces for JS/TS, indentation for Python), and every identifier occurrence is recorded
  per file. That is why it has no dependencies and indexes a few hundred files per second.
- **References** to top-level symbols are resolved through the import graph, which is why precision is high.
- **Class methods are matched by name**, not by type. A method with a unique name is found wherever it is
  called (`this.app.scene.insertElementsAtIndex(...)`); for a name shared by several classes only receivers that
  can be tied to the class are listed, and the result says how many other files were not. Measured recall for
  methods is 0.93–0.94 on excalidraw and 0.53–0.74 on trpc (without and with test files) — use grep as a second
  opinion before a risky method change.
- Dynamic access (`obj[name]`), dependency injection by string, and code generated at build time are invisible.
- **The chat reads sloppy questions, not minds.** Misspelt and split names are matched to real names (up to two
  slips; names under five letters are not corrected), and unclear wording is read by the model. A vague question
  about something the code calls by a project-specific word that the question does not use can still miss:
  only everyday synonyms are known.
- Languages other than TS/JS/Python are only as good as the code-review-graph layer for that repository.
- The index lives in `~/.intelligraph/index/` (`INTELLIGRAPH_HOME`), one SQLite file per repository. It is safe
  to delete.

## Development

```bash
python -m pytest tests            # the package: scanners, index, queries, MCP server, layers, chat, docs, pod bridge
python tests/stress_server.py <excalidraw clone>   # one-minute abuse test of the MCP server (see below)
cd backend && python -m pytest tests    # the pod's own HTTP/auth tests (needs flask, requests, cryptography)
npm ci && npm run build           # the pod's UI
```

The abuse test drives a real server process through 400 mixed calls with malformed JSON and wrong arguments,
creates, edits, deletes and moves files under it, deletes its index file, runs a second server on the same
repository, and closes the pipe. Last run: no protocol errors, median 3 ms and worst 126 ms per call, every
change on disk reflected in the next answer, index rebuilt by itself, both servers exited with code 0.

```
intelligraph/     the package (stdlib only)
run.py            run it without installing
tests/            its tests
bench/            the benchmark against the TypeScript language service, and its results
backend/          the pod (Flask)
src/              the pod's UI (React)
deploy/           example Kubernetes/OpenShift manifest
```
