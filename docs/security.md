# Bug-fix agent — security overview

## What the agent may do
- **Read** one bug ticket from Azure Boards (read-only token; never writes, comments or changes state).
- **Read** code from the `bug-playground` branch of this repository.
- **After a human types `approve N`:** create a `bugfix/*` branch, push one changed file under `app/`,
  and open a **draft** pull request into `bug-playground`.

## What it can never do
Merge a pull request · push to `main` or `bug-playground` · change `tests/` or any file outside `app/` ·
touch another repository · write to Azure Boards · send secrets to the model, logs, commits or PRs.

## Protection layers
| # | Layer | Stops |
|---|---|---|
| 1 | Narrow tokens (GitHub: one repo, contents + PRs, 30 days; Azure DevOps: read-only) | Damage even if the agent's code is wrong |
| 2 | MCP servers: read-only mode, merge tool removed | Dangerous tools are not even offered |
| 3 | Allowlist policy on every call (5 tools, our repo, `bugfix/` branches, `app/` only, draft PRs into the base branch) | Anything else, even after approval |
| 4 | Human approval (`approve N` typed) | Writes without a decision |
| 5 | Patch checks (exact edits, valid Python, ≤ 20 lines, only the located file) | Large or unrelated changes |
| 6 | Database rules (`app/` only, decided once) | Stored plans outside the rules |
| 7 | Fingerprint of the original file | Pushing a fix made for an outdated file |
| 8 | The repo's own tests before and after the fix | Fixes that don't work or break something |
| 9 | Pre-flight scanner (auto-run tasks, obfuscated code, download-and-execute, blockchain loaders) | Running tests in a poisoned repo |
| 10 | Locked Docker container (no network, read-only, no secrets, limits, non-root) | Malicious code the scanner misses |
| 11 | GitHub rulesets (`bug-playground` only via PR; no force push or deletion) | Mistakes and attacks at the platform level |
| 12 | Data handling: ticket text is data, no names or emails, model text in PRs defused | Prompt injection and data leaks |

Evidence: `tests/test_attacks.py` assumes a **completely fooled model** and checks that layers 2–12 still hold;
`tests/test_policy.py`, `test_patch.py`, `test_preflight.py` and `test_suite.py` cover each layer.

## Incident (4 Dec 2026)
A VS Code task that ran obfuscated JavaScript when the folder was opened, and a Python file that loaded code
from a blockchain transaction, had been committed (20 and 27 Nov). They were removed from both branches,
`.vscode/` is now ignored, and `.env` was confirmed never pushed. Follow-up with IT and credential rotation.
**Lessons:** never open untrusted projects with automatic tasks allowed; review every file in a commit.

## Known limits and open items
- PRs are authored by a personal account (personal token). For company use: a dedicated bot identity (GitHub App).
- The scanner only knows patterns we have seen; the container is the second line of defence.
- A misled model can still propose a wrong (but small, tested) fix: humans review every PR.
- The test image's dependencies come from `requirements.txt`: rebuild it after changes and keep versions pinned.
- The current model is a free cloud tier: not approved for company code. Company use needs an approved
  provider or a local model.
- Secrets live in `.env` on one laptop: a secret manager is the next step for shared use.

## Credential checklist
- [ ] GitHub fine-grained token: this repo only, Contents + Pull requests read/write, ≤ 30 days
- [ ] Azure DevOps token: Work Items **read** only
- [ ] LLM API key: separate key for this project, revoked when not in use
- [ ] Never paste tokens or `.env` into chats, tickets, commits or logs
- [ ] Before every commit: `git diff --cached | Select-String -Pattern "<token prefixes and company names>"`
- [ ] After any suspected compromise: revoke and recreate every token from a clean device

## Automatic trigger and approval page (Day 16–17)
| Part | Reachable from | Protection |
|---|---|---|
| Receiver (`/hooks/azure-devops`) | Internet, through the tunnel or server HTTPS | Basic auth, size limit, takes only the work item ID, no API docs |
| Worker | Nothing (no port) | Re-reads the ticket read-only, checks Bug type and exact tag before any LLM call |
| Approval page | This machine only (SSH tunnel on a server) | Loopback and Host checks, form token, typed confirmation, no scripts, escaped model text |
| Tunnel | Internet | Only while testing; subscription disabled when off |

## Incident (14 Dec 2026)
Between 9 and 14 Dec, four commits were pushed to `main` under the owner's name from other machines
(time zones −08:00 and +00:00; one through GitHub's website or API):
- `.gitignore` stopped ignoring `.env` and added `config.bat` (reverted by the last of the four commits);
- `app/utils/session.py`: on import, reads an Ethereum transaction (`api.ethplorer.io`,
  `ethereum.publicnode.com`), decodes JavaScript from it and runs it with `node`; imported from `app/main.py`;
- `app/helpers/validation_helper.py`: a second copy of the loader, plus decoy helper files.

**Found:** after `git pull`, `uvicorn app.main:app` failed with `ModuleNotFoundError` on the first new import,
before the loader's import was reached.
**Cleaned:** commit `65a026a` restores exactly the files of `3b255f9` (verified identical); the commits
remain in history.
**Root cause:** push access to the account had not been revoked after the 4 Dec incident.

Remediation (tick only when done):
- [ ] New GitHub password, two-factor on, other sessions signed out
- [ ] All old GitHub tokens, unknown SSH keys and unknown apps removed; security log reviewed
- [ ] New Groq key, Azure DevOps token and webhook password
- [ ] IT informed (commit ids, files, domains) and laptop checked
- [ ] Repository made private
- [ ] Owner of the "no force push" ruleset on `main` confirmed

**Lessons:** rotate every credential right after an incident, before cleaning up; after `git pull`, review
incoming commits (`git log -p HEAD..origin/main`) before running anything; commits in your name from
unfamiliar time zones are a warning sign.