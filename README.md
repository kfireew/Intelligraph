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
| excalidraw (911 files, 200 symbols) | **intelligraph** | **323 tok** | **156 tok** | 0.996 | **0.985** |
| | grep + read the file | 6,535 tok | 809 tok | 1.000 | 0.770 |
| | previous Intelligraph MCP | 3,415 tok | 939 tok | 0.436 | 0.133 |
| trpc (1,608 files, 200 symbols) | **intelligraph** | **253 tok** | **133 tok** | 0.997 | **0.939** |
| | grep + read the file | 2,245 tok | 3,335 tok | 1.000 | 0.144 |
| | previous Intelligraph MCP | 1,298 tok | 961 tok | 0.574 | 0.072 |
| zustand (58 files, 33 symbols) | **intelligraph** | **168 tok** | **126 tok** | 1.000 | **0.912** |
| | grep + read the file | 1,849 tok | 1,043 tok | 1.000 | 0.599 |
| | previous Intelligraph MCP | 1,566 tok | 946 tok | 1.000 | 0.054 |

Indexing takes about 5 s for excalidraw and 3–5 s for trpc from nothing; afterwards only changed files are rescanned.
Every file a result quotes is re-checked against the disk on that call, and a lookup that finds nothing re-scans
for new files before answering, so an agent can look up a function it wrote a moment ago.

What these numbers do **not** show: that a whole agent session gets cheaper. They are per tool result.
In two small trials with a capable model (not Qwen), answers were equally correct with and without the index;
in the second, the model read about a third less tool output with it, and 2.5–4× less on method lookups.
See [bench/README.md](bench/README.md) for the trials, for class methods (the weak spot), and for what was
not tested.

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
