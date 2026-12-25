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
| excalidraw (911 files, 200 symbols) | **intelligraph** | **301 tok** | **156 tok** | 0.996 | **0.985** |
| | grep + read the file | 6,535 tok | 809 tok | 1.000 | 0.770 |
| | previous Intelligraph MCP | 3,415 tok | 938 tok | 0.436 | 0.133 |
| trpc (1,608 files, 200 symbols) | **intelligraph** | **197 tok** | **133 tok** | 0.992 | **0.865** |
| | grep + read the file | 1,940 tok | 2,904 tok | 0.992 | 0.092 |
| | previous Intelligraph MCP | 855 tok | 992 tok | 0.744 | 0.066 |
| zustand (58 files, 33 symbols) | **intelligraph** | **156 tok** | **126 tok** | 1.000 | **0.912** |
| | grep + read the file | 1,849 tok | 1,043 tok | 1.000 | 0.599 |
| | previous Intelligraph MCP | 1,566 tok | 945 tok | 1.000 | 0.054 |

Indexing takes 5 s for excalidraw and 3 s for trpc from nothing; afterwards only changed files are rescanned.
Every file a result quotes is re-checked against the disk on that call, and a lookup that finds nothing re-scans
for new files before answering, so an agent can look up a function it wrote a moment ago.

What these numbers do **not** show: that a whole agent session gets cheaper. They are per tool result.
In a small trial with a capable model, both arms solved easy tasks with a similar total. See
[bench/README.md](bench/README.md) for that trial, for class methods (the weak spot), and for what was not tested.

## Quick start

Needs Python 3.10 or newer. Nothing else.

```bash
git clone <this repository> ~/tools/intelligraph        # or download intelligraph.zip from a pod
cd ~/code/my-project
python ~/tools/intelligraph/run.py init
```

`init` indexes the project and prints the entry to paste into your agent's config, with real paths filled in:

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

No plugin, hook or long agent prompt is needed. The server describes itself to the agent in five lines; the
optional [AGENTS.md](AGENTS.md) says the same thing for agents that read one.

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

1. The question is matched against the index without a model: identifiers it names, plain words that are exactly
   an exported symbol, then a ranked search. "Who uses / what breaks" questions get the usage list; "how does X
   work" gets X's source (and, when X is a one-line alias, the function it wraps); "overview" gets the map.
2. That evidence is cut to a budget (2,200 tokens by default) and sent with a nine-line prompt that tells the
   model to answer first, cite `path:line` exactly as given, and say so when the evidence does not answer.
3. Only when nothing in the question matched the index is the model asked once for search terms.
4. Paths in the answer that are not in the evidence are flagged.

For thinking models, reasoning is stripped from the answer and the token limit leaves room for it. To turn
thinking off on servers that support it:

```bash
export INTELLIGRAPH_LLM_EXTRA_BODY='{"chat_template_kwargs": {"enable_thinking": false}}'
```

## Documentation

```bash
intelligraph docs                 # writes docs/intelligraph/ : README.md + one page per module
intelligraph docs --llm           # adds a model-written paragraph per module
intelligraph docs --all           # every connected repository
```

Each module page lists what it exports, what it depends on and what depends on it, with locations. Without
`--llm` it is fully deterministic and costs no tokens.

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
  methods is 0.93 on excalidraw and 0.50 on trpc — use grep as a second opinion before a risky method change.
- Dynamic access (`obj[name]`), dependency injection by string, and code generated at build time are invisible.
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
