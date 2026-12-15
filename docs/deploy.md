# Deploying the bug-fix agent

Deployment is automatic: every push to `main` (or a manual run in **Actions → Deploy bug-fix agent →
Run workflow**) runs `.github/workflows/deploy.yml` on a self-hosted GitHub Actions runner installed on
the server. The workflow writes `.env` from GitHub secrets and variables, builds the images, starts the
services with `docker compose --profile app up -d`, checks them, and deletes `.env` again.

## What runs on the server
| Service | Listens on | Purpose |
|---|---|---|
| `db` (Postgres) | 127.0.0.1:5433 | Plans and jobs (volume `fde-agent_pgdata`) |
| `migrate` | — | Applies database migrations, then exits |
| `receiver` | 127.0.0.1:8787 | Azure DevOps webhook (`POST /hooks/azure-devops`) |
| `worker` | — | Turns queued jobs into plans; starts containers on the server's Docker |
| `approvals` | 127.0.0.1:8790 | Approval page; internal only |

The worker and the approval page start two kinds of containers on the server's Docker: the official
GitHub MCP server (`ghcr.io/github/github-mcp-server`) and the locked test container
(`fde-sprint-tests:latest`, no network, read-only). They need `/var/run/docker.sock` and the folder
`/var/lib/fde-agent/tmp` (created automatically).

## What the server needs (one-time, DevOps)
1. Linux x86_64 with Docker Engine and the Docker Compose plugin.
2. A self-hosted GitHub Actions runner registered to this repository only, with the label `fde-agent`,
   running as a user in the `docker` group, installed as a service.
3. Outbound internet: GitHub and ghcr.io, the Python and npm package registries, Azure DevOps, the LLM
   endpoint.
4. HTTPS reverse proxy: a public address forwarding **only** `/hooks/azure-devops` to
   `http://127.0.0.1:8787`. Everything else stays closed.
5. The approval page (`127.0.0.1:8790`) is not published. Developers open it through an SSH tunnel
   (`ssh -L 8790:127.0.0.1:8790 user@server`, then http://localhost:8790) or the company VPN.

## Repository settings: Settings → Secrets and variables → Actions
GitHub does not allow names starting with `GITHUB_`, hence the `AGENT_GITHUB_*` names.

| Name | Type | Value |
|---|---|---|
| `POSTGRES_PASSWORD` | secret | long random value (letters, digits, `-`, `_` only) |
| `OPENAI_API_KEY` | secret | LLM API key |
| `AGENT_GITHUB_TOKEN` | secret | fine-grained token: this repo only, Contents + Pull requests read/write |
| `ADO_MCP_AUTH_TOKEN` | secret | Azure DevOps token: Work Items **read** only |
| `WEBHOOK_PASSWORD` | secret | long random value; the same value goes into the service hook |
| `POSTGRES_USER`, `POSTGRES_DB` | variable | e.g. `fde`, `fde` |
| `OPENAI_MODEL`, `OPENAI_BASE_URL` | variable | model name; base URL of the OpenAI-compatible endpoint |
| `AGENT_GITHUB_OWNER`, `AGENT_GITHUB_REPO`, `AGENT_GITHUB_BASE_BRANCH` | variable | `avi927`, `fde-sprint`, `bug-playground` |
| `ADO_ORG`, `ADO_PROJECT` | variable | Azure DevOps organization and project |
| `WEBHOOK_USER`, `AGENT_TRIGGER_TAG` | variable | `azdo-hook`, `agent-ready` |
| `LLM_TIMEOUT_SECONDS` | variable (optional) | e.g. `120` for a slower model |

After the first deployment, point the Azure DevOps service hook to `https://<public address>/hooks/azure-devops`
with the `WEBHOOK_USER` / `WEBHOOK_PASSWORD` values.

## Before the runner is connected (security)
A self-hosted runner executes whatever the workflow files say, on the company server, with the secrets.
- The repository must be **private**, with two-factor authentication on the owner's account and all old
  tokens revoked (see the 14 Dec incident in `docs/security.md`).
- `main` only through reviewed pull requests; no force pushes.
- `deploy.yml` never runs for pull requests; `tests/test_deploy_files.py` fails if that changes.

## Checks and troubleshooting
- The workflow's last check expects: receiver without password → `401`, approval page → `200`,
  worker running. On failure it prints the last 80 log lines of every service.
- Logs on the server: `docker compose -p fde-agent --profile app logs -f worker`
- Jobs and plans: the approval page, or `docker compose -p fde-agent exec worker python -m scripts.jobs list`