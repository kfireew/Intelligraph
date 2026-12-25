# The pod

A Flask application with a React UI for teams. It clones repositories, builds their graphs and their
intelligraph index, and serves:

- a **chat** about each project, answered by your model from a small evidence pack;
- generated **documentation**;
- the **download** of the local tools (`intelligraph.zip`) and, per project, a **snapshot** that
  `intelligraph sync` pulls so a developer's agent can search a repository they have not cloned.

The pod never needs a GPU and loads no model itself; it talks to an OpenAI-compatible endpoint you configure.

## What happens to a project

1. `POST /projects/clone` — the repository is cloned (GitHub, Bitbucket Data Center with a bearer token, or any git URL).
2. The build queue runs graphify and code-review-graph on it, when they are installed.
3. An intelligraph **snapshot index** is built: symbols, resolved imports, references, and the compressed source
   text. The graphs from step 2 are merged into it as extra layers.
4. The checkout is deleted. From here on chat, documentation and sync are answered from the snapshot index in
   `<artifacts>/<project id>/intelligraph.db`.

A pull (`POST /projects/<id>/pull`) repeats 1–4.

A project follows one branch: the one given when cloning (`"branch"`, optional) or the repository's default.
The branch and commit the graphs and index were built from are stored with the project and returned by
`/projects`. `POST /projects/<id>/pull` with no body takes the latest commit of that branch;
`{"branch": "name"}` switches to another one. `GET /projects/<id>/branches` lists the remote branches and says
whether the project's branch has commits that were not pulled yet (`update_available`).

Project ids are unique across users and are never reused, also after a restart.

## Run it

```bash
pip install -r requirements.txt
npm ci && npm run build                 # builds the UI into dist/
cd backend
INTELLIGRAPH_REQUIRE_SSO=false \
INTELLIGRAPH_LLM_URL=https://your-llm-host/v1/chat/completions \
INTELLIGRAPH_LLM_MODEL=your-model \
python app.py --port 5050
```

Docker (two stages, so the application image can be rebuilt offline):

```bash
docker build -f Dockerfile.base -t intelligraph-optimised:latest .    # Python packages, git, node
npm ci && npm run build
docker build -t intelligraph:latest .                                 # copies backend/, intelligraph/, dist/
docker run -p 5050:5050 -v intelligraph-data:/app/backend/data \
  -e SECRET_KEY=<at least 32 characters> \
  -e INTELLIGRAPH_LLM_URL=https://your-llm-host/v1/chat/completions \
  -e INTELLIGRAPH_LLM_MODEL=your-model \
  intelligraph:latest
```

`build-base.ps1` and `build-app-context.ps1` package the two stages as tar files for a network without
internet access. `deploy/openshift.yaml` is an example manifest.

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `INTELLIGRAPH_LLM_URL` | – | chat completions URL used when a request does not bring its own; also the UI's default |
| `INTELLIGRAPH_LLM_MODEL` | – | default model name |
| `INTELLIGRAPH_LLM_TOKEN` | – | bearer token for that endpoint |
| `INTELLIGRAPH_LLM_EXTRA_BODY` | – | JSON merged into every model request, e.g. `{"chat_template_kwargs": {"enable_thinking": false}}` |
| `INTELLIGRAPH_LLM_TIMEOUT` | `120` | seconds |
| `LLM_ALLOWED_HOSTS` | host of `INTELLIGRAPH_LLM_URL` | comma-separated hosts the pod may send prompts to. Requests naming any other host are refused. |
| `INTELLIGRAPH_NETWORK_MODE` | `closed` | `closed`: TLS verification off by default for internal CAs. `open`: verification on. |
| `LLM_SSL_VERIFY`, `INTELLIGRAPH_GIT_SSL_VERIFY` | by network mode | override TLS verification per direction |
| `INTELLIGRAPH_REQUIRE_SSO` | `true` | require an OIDC login for anything that changes state |
| `SSO_ISSUER`, `SSO_CLIENT_ID` | – | OIDC provider (PKCE, no client secret needed) |
| `SECRET_KEY` | – | session signing key; required (32+ characters) when SSO is on |
| `INTELLIGRAPH_SITE_URL` | – | external URL of the pod, shown in setup commands |
| `INTELLIGRAPH_ARTIFACTS_DIR`, `INTELLIGRAPH_DB`, `INTELLIGRAPH_REPO_DIR` | under `backend/data/` | where indexes, the project database and temporary checkouts live. Put `backend/data` on a volume. |
| `INTELLIGRAPH_BUILD_WORKERS` | `2` | projects built in parallel |

## API

All project routes need the session cookie, or the project's access token in an `X-MCP-Token` header
(generate one in the UI's Guide panel or with `POST /projects/<id>/mcp-token`).

| Route | |
|---|---|
| `POST /api/v1/projects/<id>/completions` | `{"prompt", "conversation_history"?, "llm_url"?, "llm_token"?, "model"?, "max_tokens"?, "resolution_pct"?, "context_tokens"?}` → NDJSON stream: progress events, then one `answer` event with `answer`, `intent`, `sources`, `path_warnings`, `context_stats` |
| `POST /api/v1/projects/<id>/evidence` | `{"prompt"}` → the evidence pack the model would be sent, without calling a model |
| `GET /api/v1/projects/<id>/docs` | the generated documentation as `{"files": {"README.md": "...", "modules/...": "..."}, "report": {...}}` |
| `POST /api/v1/projects/<id>/docs` | `{}` rebuilds the pages from the index. `{"write": true, "llm_url"?, "llm_token"?, "model", "context_tokens"?, "force"?}` lets the model write the descriptions of modules whose code changed → NDJSON stream: `progress` events (`done`, `total`, `label`), then `done` with `files` and `report` |
| `GET /projects/<id>/branches` | `{"branches", "heads", "default", "current", "current_commit", "update_available", "branch_deleted"}` |
| `GET /projects/<id>/sync` | zip with the snapshot index (and the raw graphs), for `intelligraph sync` |
| `GET /download/intelligraph` | the local tools as a zip |
| `GET /status`, `GET /diagnostics` | health, installed tools, configuration summary |

`context_tokens` is the model's context window (default: `INTELLIGRAPH_CONTEXT`, 8192); evidence, history and
the answer limit are sized so the request fits in it. `resolution_pct` scales the evidence budget within that:
100 is about 30% of the window (at most 2,200 tokens), 50 and 200 are the UI's "Lean" and "Wide" settings. `path_warnings` lists file paths in the answer that were not in the evidence.

## Tests

```bash
python -m pytest tests                 # from backend/: HTTP routes, auth, clone handling
python -m pytest ../tests/test_pod.py  # chat, evidence, docs and sync against the index
python ../test_sso_closed.py --url http://localhost:5050    # connectivity check against a running pod
```
