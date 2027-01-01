FROM intelligraph-optimised:latest

WORKDIR /app/backend

COPY backend/ /app/backend/
COPY intelligraph/ /app/intelligraph/
COPY AGENTS.md run.py /app/
COPY dist/ /app/dist/

EXPOSE 5050

ENV PYTHONUNBUFFERED=1
# OpenShift runs the container as a random user id that has no home directory; git and npm want one.
ENV HOME=/tmp
ENV GRAPHIFY_MAX_WORKERS=4
ENV CRG_PARSE_WORKERS=4
ENV GRAPHIFY_VIZ_NODE_LIMIT=5000
ENV INTELLIGRAPH_NETWORK_MODE=closed
# For public internet (GitHub + OpenRouter): INTELLIGRAPH_NETWORK_MODE=open
# Individual overrides: LLM_ALLOWED_HOSTS, LLM_SSL_VERIFY, INTELLIGRAPH_GIT_SSL_VERIFY
# Chat: set LLM_ALLOWED_HOSTS and INTELLIGRAPH_LLM_URL / INTELLIGRAPH_LLM_MODEL at runtime (see README)
ENV LLM_SSL_VERIFY=false
ENV INTELLIGRAPH_GIT_SSL_VERIFY=false
ENV INTELLIGRAPH_REQUIRE_SSO=true
# SECRET_KEY must be set at runtime (min 32 chars) when REQUIRE_SSO=true

VOLUME /app/backend/data

HEALTHCHECK --interval=30s --timeout=10s --start-period=10s --retries=3 \
  CMD curl -f http://localhost:5050/status || exit 1

# exec: the server is the container's main process, so it gets the stop signal and shuts down at once
CMD ["sh", "-c", "exec python app.py --host 0.0.0.0 --port ${PORT:-5050}"]
