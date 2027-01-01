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
internet access.

## On OpenShift

`deploy/openshift.yaml` holds a volume claim, a Deployment, a Service and a Route.

1. **Image.** Build the two stages as above and push the result to a registry the cluster pulls from - the
   cluster's own (`oc registry login`, then `docker push
   default-route-openshift-image-registry.apps.<cluster>/<namespace>/intelligraph:latest`) or your company's.
   Put the image's full name in the manifest. The image needs nothing special: it runs as whatever user id
   the cluster assigns, without privileges.
2. **Secret, once.**
   ```bash
   oc create secret generic intelligraph-secrets \
     --from-literal=secret-key="$(openssl rand -hex 32)" --from-literal=llm-token=""
   ```
   It is not in the manifest on purpose: `oc apply` of the manifest must never replace the key. Sessions are
   signed with it and stored git tokens are encrypted with it; with a new key everyone is logged out and the
   stored tokens can no longer be read (people have to enter them again).
3. **Settings.** In the manifest, replace the lines marked `REPLACE`: the model's URL and host, the pod's own
   address, the SSO issuer. Set `INTELLIGRAPH_CONTEXT` to your model's context window.
4. `oc apply -f deploy/openshift.yaml`, then `oc get route intelligraph` for the address.

### What is kept, and where

| What | Where under `/app/backend/data` |
|---|---|
| projects, members, share keys, conversations, tokens, feedback | `intelligraph.db` (SQLite; an installation from before this layout keeps using `temp/intelligraph.db`) |
| each project's index and graphs | `artifacts/<project id>/` |
| checkouts while a project is being built, build logs | `repos/`, `temp/` - emptied by the pod itself, nothing to keep |

That directory is the volume claim `intelligraph-data`. It survives a pod restart, a new image, a node
failure and `oc delete deployment`; it does not survive `oc delete pvc intelligraph-data` or deleting the
namespace. To back the installation up, copy that directory (`oc rsync <pod>:/app/backend/data ./backup`) and
keep the secret; to move it, restore both.

- **One replica.** The data is one SQLite database on one `ReadWriteOnce` volume, and the build queue lives
  in the pod's memory. The Deployment uses the `Recreate` strategy so the old pod lets go of the volume
  before the new one starts. A project that was being built when the pod stopped has to be pulled again.
- **Upgrading** is a new image and `oc rollout restart deployment/intelligraph`. The pod answers the stop
  signal at once (about a second), so a rollout does not wait out the grace period.
- **Size.** An index is roughly one to three times the size of the source it covers; 10 Gi is the manifest's
  starting point. `oc exec <pod> -- du -sh /app/backend/data/artifacts/*` shows what each project takes.
- **The router's timeout.** OpenShift's router closes a connection that is silent for 30 seconds. Chat and
  documentation requests send a line every few seconds while the model works, so a slow model does not get
  cut off; the Route also carries a five-minute timeout for cloning large repositories.

### How this was checked

Not on a cluster: there is none to reach from where this was developed. What was done instead:

- The image was built with this repository's `Dockerfile` and run the way OpenShift's default (restricted)
  policy runs a container: a random user id (1000680000) that has no entry in the image and no home directory,
  group 0, all capabilities dropped, no privilege escalation, the data directory a group-writable mount. (The
  base image for that run was built from Ubuntu instead of `Dockerfile.base`'s Debian, with the same Python
  packages - the Debian mirrors were not reachable from the build machine.)
- In it: a repository was cloned and built, a question was answered from its index, a conversation was saved.
  The container was removed and started again on the same volume - everything was there. Then every file on
  the volume was aged by 25 hours and the container started again - everything was there. Before the fix in
  this version, that second restart came up with **no projects**: the database sat in the temp directory, and
  the start-up cleanup deletes temp files older than a day. A volume written by the old image, opened by the
  new one after the same 25 hours, also keeps its projects.
- `docker stop` takes about one second (it took the full 20-second grace period before).
- The manifest validates against the Kubernetes 1.29 schemas (Deployment, Service, PersistentVolumeClaim) and
  against OpenShift's published `route.openshift.io/v1` schema. The previous manifest declared a
  `DeploymentConfig` with `apiVersion: v1`, which OpenShift 4 does not accept.
- The chat was used in a browser against that container, with Qwen 3.5 9B answering.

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
| `INTELLIGRAPH_ARTIFACTS_DIR`, `INTELLIGRAPH_DB`, `INTELLIGRAPH_REPO_DIR`, `INTELLIGRAPH_TEMP` | under `backend/data/` | where indexes, the project database (`data/intelligraph.db`), temporary checkouts and build logs live. Put `backend/data` on a volume; see [On OpenShift](#on-openshift). |
| `INTELLIGRAPH_BUILD_WORKERS` | `2` | projects built in parallel |

## API

All project routes need the session cookie, or the project's access token in an `X-MCP-Token` header
(generate one in the UI's Guide panel or with `POST /projects/<id>/mcp-token`).

| Route | |
|---|---|
| `POST /api/v1/projects/<id>/completions` | `{"prompt", "conversation_history"?, "llm_url"?, "llm_token"?, "model"?, "max_tokens"?, "resolution_pct"?, "context_tokens"?}` → NDJSON stream: `progress` events, a `trace` event (`nodes`, `edges`, `summary`: the symbols the answer is built from, their files, who uses them and what they use - what the UI draws), `waiting` lines every few seconds while the model works, then one `answer` event with `answer`, `intent`, `sources`, `path_warnings`, `context_stats`. Ignore event types you do not know. |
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
