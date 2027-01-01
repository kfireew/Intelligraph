# Changelog

## 2.3.0

Two things: questions that name no code, and a first measurement of programming work instead of questions.

- **The repository's parts by feature: `map areas`.** Folders are grouped by what they reference, with the
  files everything uses left out, so that a feature spread over `libs/x`, `apps/web/.../x` and
  `apps/cli/.../x` is one line. It is made from the index alone - no model, no outside tool, standard library
  only - in under a second on 8,000 files, and it is remade only when files are added or removed. On
  repositories from 120 code files up; `INTELLIGRAPH_SOURCES=-areas` switches it off.
- **The chat uses it for questions that name no code.** "Where do we charge customers every month" has no
  name to look up. The model is shown the list of parts, names up to three, and their folders and key names
  go first in the evidence. If the answer then names none of those folders, the chat adds them in a last
  line: where to look is not left to the model. On 34 plain-language "where is X handled" questions about
  two large repositories, Qwen 3.5 9B sent the reader to the right place in 26 (16 of 17 and 10 of 17),
  against 13 before. It costs one or two more model calls for such a question (about 3,000 tokens sent
  instead of 1,200); questions that name a symbol or a file do not pay it.
  `INTELLIGRAPH_CHAT_AREAS=0` switches it off.
- **Folders called `tools` or `migrations` are no longer ranked as side files** unless they are build tools at
  the top of the repository or database migrations (`.py`, `.sql`). On a large Angular application this had
  pushed 540 files of product code down the results and out of `map`.
- **An input or output set in an Angular template is a usage of that member.** `usages
  CardComponent.title` now lists `<app-card [title]="…">`, so a rename of an input shows the templates that
  have to change (9,824 such uses on an 8,217-file application; 25 of 25 sampled were real).
- **Class members with a decorator on the same line are read.** `@Input() title = ""`, `@Output() closed =
  …`, `@HostListener("click") onClick() {` were skipped by the TypeScript reader; they are members now, with
  the decorator in what `show` prints.
- **The `lean` agent's instructions cover editing**: read only the lines to be changed, rename inside a file
  with one edit, change only what was asked. Run `intelligraph init --opencode` again to get them.
- **Programming tasks were measured**, `bench/agent_trial.py --edits`: six small changes to an 8,217-file
  Angular repository, Qwen 3.5 9B in opencode, scored on the change left in the checkout. Stock opencode did
  2 of 6 (952 s a task on a CPU); the `lean` agent with this server 4 of 6 (538 s), and 5 of 6 after the
  two fixes above.
  Where both got it right the index made it 2.4 times faster with 59% fewer tokens sent. What it did not fix:
  a rename across five files was left unfinished in every run. Per-task table in `bench/README.md`.
- The large-repository gate compares a new version on the same symbols the stored result was made with, so
  that a change in what the index holds is not mistaken for a change in how well it answers.

Honest limits: the area names are made by rule from folder names and repeat the words many folders share; a
tidier rule was tried and Qwen picked the right part less often with it (26 of 34 against 29), so the plain
one stayed. A wrong pick puts the wrong folders in front of the answer. When the chat takes an ordinary word
of the question for a name ("saved settings" for a method `saveSettings`) the parts are not asked for; that
happened in 7 of the 34 questions. All numbers are from one 9B model on a CPU, one run per task; Qwen 3.6
27B and 3.8 were not run for this version.

The index format changed; indexes are rebuilt on first use.

## 2.2.0

Several graphs, one index. The built-in reader stays the base; everything else that knows something about the
code is now a **source** that adds to it, and each is used for what it is good at.

- **Angular templates are read.** Where a component, directive or pipe is used in a template (`.html` files and
  inline `template:` strings) is now a usage like any other, with file and line. On a large Angular application
  (8,217 files) the share of template uses that `usages` lists went from 44% to 99.5%, and Qwen 3.5 9B answered
  8 of 8 "where is this component used" questions instead of 4 of 8. You can also ask by the
  name a template uses: `usages app-user-card`, `find appTooltip`, and the chat reads `<app-user-card>` as its class.
- **Sources are plug-ins.** code-review-graph and graphify are two of them, the Angular reader is a third.
  A tool nobody has written a source for is connected with a JSON facts file in `.intelligraph/facts/`
  (no code), or with one small Python file in `~/.intelligraph/sources/`. `INTELLIGRAPH_SOURCES` switches them off.
- **Sources are combined instead of one winning.** code-review-graph used to be read only for files the reader
  cannot parse. Now the calls it resolved in TypeScript and JavaScript are taken too, when the reader did not
  have them or had them only by name: a `~name` match becomes a confirmed call. Only what it read off the
  code is taken, a method call only when it knew the receiver's type, and each line is checked: all 234 such
  lines on the benchmark symbols agree with the TypeScript compiler. graphify adds usages in files where the
  reader had none.
  A usages answer says when another source contributed.
- **A re-export line counts as a use.** `export { X } from "./x"` has to change when `X` is renamed, so `usages X`
  lists it. Files that use a symbol and are listed: 94.0% to 97.0% on the same application.
- **Outside facts cannot go stale silently.** When a file changes, what the outside graphs said about it is
  dropped until the graph is rebuilt, and `status` says what each source added and whether it was made at
  another commit than the code is at.
- **A gate for large repositories**, `bench/large_repo.py`: index time and memory, the share of usages found,
  template uses, typo tolerance and answer sizes on any checkout, compared against a stored result. It exits
  with an error when a number gets worse. The stored results are in `bench/results/large/`.

Honest limits, all measured (see `bench/README.md`): on the TypeScript repositories tested, the outside graphs
did not add a single file to "which files use this symbol"; their worth is other languages, confirmation, and
names for the overview. Angular templates are matched by selector, not by NgModule scope.

Input from the repository is not trusted: a malformed or hostile facts file, graph file or template cannot
stop the index, is read in linear time, and a template path cannot point outside the repository.

Also: the index no longer needs SQLite 3.33 (the system Python of older enterprise Linux ships 3.26), and a
snapshot keeps the text of files a source added. The index format changed; indexes are rebuilt on first use.

## 2.1.0

- **`intelligraph graphs`** builds the optional code-review-graph and graphify graphs for every connected
  repository with whatever tools the machine has, and merges them into the index. A tool that is missing, fails
  or hangs is reported and skipped; the index never depends on it. `--check` only reports what is there.
- **Python 3.8 and 3.9 are supported** (3.10 was the stated minimum). The test suite passes on 3.8, 3.9, 3.10
  and 3.13 on a Python with no packages installed, and a test now fails if any file of the package imports
  something outside the standard library.
- The README says what each graph is used for and what is ignored when they overlap.

## 2.0.0

Intelligraph 2.0 is a rewrite. It is one small Python package with no dependencies that gives a coding agent "where is it, what does it look like, who uses it" in a few hundred tokens, plus a chat, a documentation generator and a web UI built on the same index. It was built and tested for small local models (Qwen-class, short context windows).

## What is in it

- **MCP server** with five tools (`find`, `show`, `usages`, `map`, `trace`) for opencode and Claude Code. One server answers for several repositories, including ones you have not cloned.
- **CLI**: the same tools, plus `index`, `docs`, `ask`, `sync`, `init`.
- **Chat** that answers from a ~2,000-token evidence pack and checks the paths it cites. Questions can be typed the way people type them: typos, names split into words, no capitals, rambling, pasted logs. What was assumed is stated in the answer.
- **Documentation generator**: an overview and a page per module from the index; a model can write the descriptions, and only modules whose code changed are rewritten.
- **Web UI ("the pod")**: chat, graph, documentation and branches for a team. While an answer is written, the chat shows the part of the code graph it is built from.

## Measured

- Reading a symbol: 323 tokens instead of 6,535 for grep plus reading the file (excalidraw); listing its usages: 157 instead of 809, at 0.996 recall against the TypeScript language service.
- In opencode with Qwen 3.5 9B, seven navigation tasks: 4 of 7 right without the server, 6 of 7 with it; with the `lean` agent a whole session stayed under 5,500 tokens.
- Chat with Qwen 3.5 9B: 10 of 10 on well-formed questions; 25 of 25 on messy and hostile ones after three rounds of fixes, every answer read by hand. Qwen 3.6 27B on seven of those: 6 of 7, then 7 of 7 after one more fix.
- A name typed with one typo is found 99-100% of the time without any model (0% before).

These were run on a CPU with quantised models (Qwen 3.5 9B Q4_K_M; Qwen 3.6 27B Q3_K_S). Qwen 3.8 and full-precision weights on a GPU were not run. Method, result files and how to repeat it on your own server are in `bench/README.md`.

## Upgrading the pod from 1.x

- **OpenShift**: `deploy/openshift.yaml` is now a `Deployment` (the old `DeploymentConfig` with `apiVersion: v1` is not accepted by OpenShift 4). The secret is no longer in the manifest: create it once with `oc create secret generic intelligraph-secrets ...` as shown in the README, and keep the same `secret-key` you used before, or stored git tokens can no longer be read.
- **Data loss fix**: the project database could be deleted by the start-up cleanup when the pod restarted after a day without writes. It is now kept out of the temp directory and the cleanup never touches it. An existing installation keeps using its database where it is.
- Everything to keep is under `/app/backend/data`; put that one directory on a volume. See "On OpenShift" in `backend/README.md`.
- The embedding models and their Python dependencies are gone. The chat reads questions against the index and, when the wording is unclear, with the chat model you already run.
- The chat endpoint's NDJSON stream has two new event types, `trace` and `waiting`. Clients should ignore event types they do not know.

## Known limits

- A vague question that uses different words from the code can miss; only everyday synonyms are known.
- Names under five letters are not typo-corrected.
- Usage lists for methods are less complete than for functions and types; the README gives the numbers.
- The OpenShift manifest was validated against the schemas and the image was run the way OpenShift runs it (random user id, data on a volume, restarts), but it was not applied to a real cluster.

## 1.x

Versions 1.2 and earlier were developed in a private repository.
