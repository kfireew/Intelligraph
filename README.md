# Intelligraph

A code index that lets a coding agent answer "where is it, what does it look like, who uses it" in a few hundred
tokens instead of a grep dump and a file read.

It is one small Python package with no dependencies, used five ways:

| | |
|---|---|
| **MCP server** | five tools for opencode / Claude Code: `find`, `show`, `usages`, `map`, `trace` |
| **CLI** | the same tools from a terminal, plus `index`, `graphs`, `docs`, `ask`, `sync` |
| **Chat** | answers a question with your model from a ~2,000-token evidence pack, and checks the paths it cites |
| **Docs** | generates a Markdown overview and a page per module straight from the index |
| **Web UI** ("the pod") | chat, graph, documentation and branches for a team, in a browser; [runs on OpenShift](#the-pod-web-ui-optional) |

One server can answer for several repositories at once, including repositories you have not cloned.

![The chat while it works out an answer: the symbols the answer is built from, who uses them and what they use](docs/chat-graph-walk.png)

*The pod's chat while the model writes. What is drawn is the part of the index the answer is built from -
here `createStore`, the five places that use it and the one function it calls - not decoration.*

**Contents:** [Measured results](#measured-results) · [Tested with Qwen](#tested-with-qwen) ·
[Quick start](#quick-start) · [Small context windows](#small-context-windows) · [The five tools](#the-five-tools) ·
[Several repositories](#several-repositories-one-server) · [Chat](#chat) · [Documentation](#documentation) ·
[Branches](#branches) · [The pod and OpenShift](#the-pod-web-ui-optional) ·
[How it works, and where it does not](#how-it-works-and-where-it-does-not) · [Development](#development) ·
[Changelog](CHANGELOG.md)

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

**Programming in opencode** — six small changes to a large Angular repository (bitwarden/clients, 8,217 files),
Qwen 3.5 9B, 16k window, 25 minutes per task. What is scored is the change left in the checkout:

| | done right | out of time or window overflowed | average time (CPU) | average largest request |
|---|---:|---:|---:|---:|
| opencode alone | 2 of 6 | 3 | 952 s | 13,410 tok |
| `lean` agent + this server | 4 of 6 | 2 | 538 s | 8,334 tok |
| the same, after two fixes the first run led to | 5 of 6 | 0 | - | 9,351 tok |

- On the two tasks both got right (change a function that is named), the index made it 2.4 times faster with
  59% fewer tokens sent: 181 s against 433 s.
- The two tasks that describe a behaviour and name no code ("a half-done login is thrown away after 5
  minutes, make it 10") were not done at all without the index - a grep for "5 minutes" returned 43,000
  tokens - and were done in four to five minutes with it, through `find` with plain words.
- Renames were the weak spot for both. The index listed every place in one call; the model then overflowed
  its window reading whole files to edit them. After the `lean` agent was told to read only the lines it
  changes, and `usages` learned to list the templates that set a component input, the input rename was done
  right; the function rename still left 2 of 8 places in a test file and reported success.

**Chat, questions that name no code** — 34 plain-language "where is X handled" questions about two large
repositories (bitwarden/clients and SAP spartacus), written without the words the code uses. Qwen 3.5 9B,
context 8,192, answers read by hand:

| | bitwarden | spartacus |
|---|---:|---:|
| the chat before (2.2.0) | 7 of 17 | 6 of 17 |
| with the repository's parts to pick from (2.3.0) | 10 of 17 | 16 of 17 |

The model is shown the list of parts (`map areas`), picks up to three, and their folders lead the evidence;
when its answer names none of them the chat adds them itself. One to two more model calls for such a
question. What holds bitwarden back is in [bench/README.md](bench/README.md#what-was-built-from-it-230).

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

These are small samples: one run per task, differences of one task are noise, and times are for a CPU.
The per-task tables, every tool call, answer and diff, and how to repeat it on your own server
(`bench/agent_trial.py`, `bench/chat_eval.py`) are in [bench/README.md](bench/README.md#trials-with-qwen-in-opencode).

## Quick start

Needs Python 3.8 or newer. Nothing else: no package is installed and nothing is downloaded, so it runs on a
network without internet access. Copy the folder there and start it with `run.py`. (The test suite is run on
3.8, 3.9, 3.10 and 3.13, on a Python with no packages at all.)

```bash
git clone https://github.com/kfireew/intelligraph-core ~/tools/intelligraph        # or download intelligraph.zip from a pod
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

**`map`** — the layout of the project, a directory, or the connected repositories. `map areas` lists the
repository's parts by feature.

```
$ intelligraph map packages/excalidraw/data
packages/excalidraw/data/ — 17 files
  blob.ts (548): getDataURL, isImageFileHandle, loadFromBlob, parseLibraryJSON, resizeImageFile, normalizeFile
  restore.ts (1477): restoreElements, restoreAppState, bumpElementVersions, restoreLibraryItems, …
  ...
```

A feature rarely lives in one folder: its library, its pages and its commands sit in different places of the
tree. `map areas` groups the folders by what they reference, so that each line is one part of the product.
It is made from the index alone (no model, no outside tool), for repositories from 120 code files up:

```
$ intelligraph map areas
areas of excalidraw — 11 parts, folders grouped by what they reference:
1. excalidraw / packages / components - packages/excalidraw/components, packages/excalidraw/actions
2. packages / element / math - packages/element/src, packages/common/src, packages/math/src
5. excalidraw / data / components - excalidraw-app, excalidraw-app/data, excalidraw-app/components
7. TTDDialog / components / excalidraw - packages/excalidraw/components/TTDDialog, packages/excalidraw/components/TTDDialog/Chat, …
9. excalidraw / packages / renderer - packages/excalidraw/renderer, packages/excalidraw/scene
  ...
→ map <folder> to look inside one, find <words> to search
```

It is for the moment you look for a feature and have no name to search for. The name before the dash is
only the three words most of the part's folders share; the folders are the information. On a large
repository the list is cut to the answer limit by leaving the names out and showing fewer folders per line,
never by dropping parts.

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

### Sources: several graphs, one index

The built-in reader is the base. It covers TypeScript, JavaScript, Python and Markdown and needs nothing
installed, so it is always there. Everything else that knows something about the code is a **source**, and
each one is used for what it is good at:

| Source | Needs | What it adds |
|---|---|---|
| built-in reader | nothing | every symbol, reference and import in TS/JS/Python, with exact lines |
| Angular templates (`ng`) | nothing: it reads the checkout, and is on when a `package.json` depends on `@angular/core` | where components, directives and pipes are used in templates (`.html` files and inline `template:` strings); which templates set an input or listen to an output of a component (`usages CardComponent.title`); lets you ask by the name a template uses (`usages app-user-card`) |
| [code-review-graph](https://pypi.org/project/code-review-graph/) (`crg`) | its `graph.db` | symbols and calls in languages the reader cannot read (Java, Go, C#, …); calls in TS/JS that it resolved and the reader had only by name or not at all; execution flows for `map` |
| graphify | its `graph.json` | usages in files where the reader had none; names for areas of the codebase in `map` |
| facts files (`facts`) | a JSON file in `.intelligraph/facts/` | whatever another tool exports: symbols, usages, notes |
| areas (`areas`) | nothing: it is worked out from the index, and is on from 120 code files up | the repository's parts by feature (folders grouped by what they reference), for `map areas` and for chat questions that name no code |
| your own | a Python file in `~/.intelligraph/sources/` | anything |

Three rules keep them from getting in each other's way:

- **Sources add, they never replace.** A fact the index already has is counted, not stored twice. A fact only
  one source knows is stored under that source's name, and the answer says so
  (`of these, from Angular templates: 12`).
- **Only what a source is sure of is taken.** From code-review-graph that is the calls it read off the code
  (not the ones it inferred from a bare name); a method call only when it knew the type of the receiver, which
  is the one thing it has and the reader has not; and each one is checked against the line it points at.
  Checked against the TypeScript compiler, all 234 such additions on the sampled symbols were right
  (213 on excalidraw, 21 on trpc).
- **A fact is dropped when its file changes.** An outside graph describes the code as it was when the graph was
  built. When you edit a file, the reader re-reads it and what the graphs said about that file goes, until the
  graph is rebuilt. `status` says when a graph was made at another commit than the code is at.

`intelligraph status` shows what each source added:

```
shop: /home/you/code/shop (main @ a9d6ae8) — 9339 files, 75584 symbols, 315193 references [ready; layers: scan+crg+graphify+ng]
  + code-review-graph: 252 files in other languages (2,272 symbols, 3,340 calls), 18,438 usages in TypeScript/JavaScript the reader had only by name or not at all, 12 flows
  + graphify: 34 usages in files where the reader had none
  + Angular templates: 19,753 uses in 1,255 templates of 1,442 components, 91 directives, 29 pipes
```

What this is worth, measured on a large Angular application (bitwarden/clients, 8,217 files, 1.1 M lines; method
and all numbers in [bench/README.md](bench/README.md#a-large-repository-and-several-sources)):

| | reader alone, 2.1 | all sources, 2.2 |
|---|---:|---:|
| uses of a component in a template that `usages` lists | 44% | 99.5% |
| files that use an exported symbol and that `usages` lists | 94.0% | 97.0% |
| largest `usages` answer | 1,420 tokens | 1,420 tokens |

The second row is the reader's own gain (a re-export line such as `export { X } from "./x"` now counts as a
use). The outside graphs did not add a single file to it on this repository: what code-review-graph adds for
TypeScript is certainty (a call matched by name becomes a confirmed call), and what both add is other languages
and names for `map`. They are worth building when the repository has code the reader cannot read. A small
model answering eight "where is this component used" questions got 4 right before and 8 after (Qwen 3.5 9B).

**Connecting another tool** takes no code. Let it write a file like this into `.intelligraph/facts/`:

```json
{
  "source": "javagraph",
  "commit": "a9d6ae8c",
  "symbols": [{"path": "svc/Job.java", "name": "run", "kind": "method", "parent": "Job", "line": 40, "end": 71,
               "signature": "void run(Config c)", "doc": "Runs one billing job."}],
  "usages":  [{"path": "web/src/api.ts", "line": 12, "in": "loadJobs",
               "target_path": "svc/Job.java", "target": "Job.run", "kind": "call"}],
  "notes":   [{"about": "svc", "kind": "area", "text": "Billing jobs: Job, Scheduler"}]
}
```

Every list is optional, and the file is data: nothing in it is run. For more than that, a source is one small
Python file in `~/.intelligraph/sources/` (your own folder; a repository cannot add code this way):

```python
import os

from intelligraph.sources import Facts, Source, register

class Owners(Source):
    name, title, provides = "owners", "team ownership", ("notes",)

    def locate(self, idx):                       # where is my input for this repository? "" = none
        path = idx.abspath("OWNERS")
        return path if os.path.isfile(path) else ""

    def ingest(self, idx, where):                # replace my facts in the index
        self.clear(idx)
        facts = Facts(idx, self.name)
        for line in open(where):
            folder, _, team = line.strip().partition(" ")
            facts.note(folder, "area", f"{folder}: owned by {team}")
        return facts.done()

register(Owners())
```

`Facts` has `file()`, `symbol()`, `usage()` and `note()`, and applies the rules above. A source is read again
only when its input changes. `INTELLIGRAPH_SOURCES=off` switches every source off, `INTELLIGRAPH_SOURCES=-crg,-graphify`
some of them.

**Building the outside graphs.** Do not count on the graph files being there, or on the tools being installed:

```bash
intelligraph graphs              # build what this machine can build, then merge it into the index
intelligraph graphs --check      # only report which tools and graphs are there
intelligraph graphs --if-missing # leave existing graphs alone (for a scheduled job)
```

It covers every repository connected to the project. Each tool is looked for on `PATH`, next to the running
Python and as a module; one that is missing, crashes or runs longer than `--timeout` (900 s) is reported and
skipped, and the index is built either way:

```
mixed  (/home/you/code/mixed)
  code-review-graph  built in 0.7 s
  graphify           not installed - no `graphify` command and no `graphify` module on this machine
  index: layers scan+crg
    + code-review-graph: 3 files in other languages (8 symbols, 5 calls), 1 flow
```

The graph files are kept out of `git status` through `.git/info/exclude`; the repository's own `.gitignore`
is not touched. The exit code is 0 unless `--strict` is given. Graphs are re-read whenever their file changes.
graphify names its areas with a model; run without one it writes "Community 1, 2, 3 …", and those are ignored.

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
3. **A question that names no code gets the repository's parts.** "Where do we charge customers every
   month" has no name to look up, and searching for its words finds whatever happens to contain them. So the
   model is shown the list of the repository's areas (`map areas`) and asked for up to three numbers; the
   folders and key names of the areas it picks go at the top of the evidence. One short extra call (the list
   is about 2,000 tokens on a repository of 8,000 files), made only when the question names no symbol or file
   and the repository is large enough to have areas. Where to look is not left to the answering model: if
   its answer names none of the picked folders, the chat adds them in a last line ("Where to look, picked
   from the map of the repository: …"). `INTELLIGRAPH_CHAT_AREAS=0` switches it off.
4. "Who uses / what breaks" questions get the usage list; "how does X work" gets X's source (and, when X is a
   one-line alias, the function it wraps); "overview" gets the map. The evidence is cut to a budget (about
   30% of the model's context window, at most 2,200 tokens) and sent with a short prompt that tells the model
   to answer first, cite `path:line` exactly as given, and say so when the evidence does not answer.
5. Paths in the answer that are not in the evidence are flagged, and a usage list is completed from the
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
`intelligraph sync`. It loads no model itself; it talks to the OpenAI-compatible endpoint you give it.

While an answer is being written, the chat's background shows what it is built from. First a search ring
sweeps a field of unnamed dots; once the question has been located in the index, the symbols it is about
appear by name with the files they are in, the places that use them and what they call, and the graph is
walked edge by edge in the order it was reached. Every name drawn comes from the index for that question. A
message that is not about the code draws nothing, and with "reduce motion" set in the browser or the operating
system the graph is shown without movement.

### Deploying it on OpenShift

```bash
docker build -f Dockerfile.base -t intelligraph-optimised:latest .     # Python packages, git, node
npm ci && npm run build                                                # the UI, into dist/
docker build -t <your-registry>/<namespace>/intelligraph:latest . && docker push <your-registry>/<namespace>/intelligraph:latest

oc create secret generic intelligraph-secrets \
  --from-literal=secret-key="$(openssl rand -hex 32)" --from-literal=llm-token=""
oc apply -f deploy/openshift.yaml         # after putting your image, model URL and host names in it
```

**What is kept.** Everything the pod knows - projects, their indexes and graphs, conversations, tokens - is
under one directory, `/app/backend/data`, and the manifest puts that directory on a persistent volume claim.
Restarting or replacing the pod, or rolling out a new image, does not touch it. Two things have to stay the
same for the data to remain usable: the volume claim, and the `secret-key` (stored git tokens are encrypted
with it), which is why the secret is created once by hand and is not part of the manifest.

Checked by running the image the way OpenShift's default policy runs it (a random user id with no home
directory, no privileges, data on a group-writable volume): a project was added, the container was replaced,
and the project, its index and its conversations were still there - also after every file had been aged by
25 hours, which is the case that used to lose the project database. The manifest is validated against the
Kubernetes and OpenShift Route schemas. It has **not** been applied to a real OpenShift cluster from here.
Details, upgrade and backup notes: [backend/README.md](backend/README.md#on-openshift).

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
  only everyday synonyms are known. An ordinary word of the question that the repository never uses, and has
  no known synonym for, can be reported as "not found" ahead of the real answer.
- Languages other than TS/JS/Python are only as good as the source that covers them for that repository
  (code-review-graph, or a facts file).
- **Angular templates are matched by name, not by module.** A tag, attribute or pipe is tied to the class that
  declares that selector; which NgModule a template is compiled in is not worked out. When two classes declare
  the same selector the nearest one in the folder tree is taken, and a selector declared in a test file only
  counts inside that test. Components created only in code (`createComponent`, routes) are not template uses.
  An input or output set on a component's tag is a usage of that member, by its own name: an aliased input
  (`@Input("label")`), an input set from a test with `setInput("name", …)`, and what a component's own
  template reads (`{{ title }}`) are not listed.
- **Areas are a grouping, not an architecture.** `map areas` puts folders together that reference each other,
  leaving out the files everything uses. Its names are the commonest words of the folder paths, so they
  repeat (`packages`, `feature`) and a feature whose folders do not say what it is gets a name that does not
  either; leftover folders end up in mixed areas. In the chat the
  model picks from the list, and a wrong pick puts the wrong folders in front of the answer.
- The index lives in `~/.intelligraph/index/` (`INTELLIGRAPH_HOME`), one SQLite file per repository. It is safe
  to delete.

## Development

```bash
python -m pytest tests            # the package: scanners, index, queries, MCP server, sources, chat, docs, pod bridge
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
