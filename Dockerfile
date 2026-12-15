# Day 18: the agent's app image (webhook receiver, worker, approval page).
# deploy.yml builds it on the server; docker-compose.yml runs it (profile "app").
FROM docker:27-cli AS dockercli

FROM python:3.14-slim

# git: the test step clones the repository. Node/npm: the Azure DevOps MCP server runs with npx.
RUN apt-get update \
 && apt-get install -y --no-install-recommends git nodejs npm ca-certificates \
 && rm -rf /var/lib/apt/lists/*

# Only the Docker command-line tool, no Docker engine: the worker and the approval page start the
# GitHub MCP server and the locked test container on the server's own Docker (see docker-compose.yml).
COPY --from=dockercli /usr/local/bin/docker /usr/local/bin/docker

WORKDIR /app

# pip freeze on Windows lists Windows-only packages; they don't exist for Linux, so leave them out.
COPY requirements.txt .
RUN grep -viE '^(pywin32|pywinpty|win32[-_]setctime)==' requirements.txt > requirements-linux.txt \
 && pip install --no-cache-dir -r requirements-linux.txt \
 && rm requirements-linux.txt

COPY app ./app
COPY scripts ./scripts
COPY migrations ./migrations

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1