"""Day 17: the approval page. Review the agent's plans in a browser and approve or reject them.

It answers only on 127.0.0.1 and refuses any other client or Host, so it is never on the
internet: the tunnel forwards only the webhook receiver's port, and on a server you open
this page through an SSH tunnel. Approving runs exactly the same code as
`review_plan approve`: the file check, the tests in the locked container, then a DRAFT PR.
"""

from __future__ import annotations

import html
import ipaddress
import logging
import os
import secrets
import threading
from dataclasses import dataclass
from typing import Annotated

import anyio
from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.agent.hub import McpHub
from app.agent.job_store import list_jobs
from app.agent.plan_store import StoredPlan, get_plan, list_plans, list_waiting_plans
from app.agent.publish import PublishError, approve_and_publish, reject
from app.agent.worker import describe
from app.db import get_connection

log = logging.getLogger(__name__)

LOCAL_CLIENTS = {"127.0.0.1", "::1"}
DOCKER_BRIDGE_NET = ipaddress.ip_network("172.16.0.0/12")


def _is_allowed_client(host: str) -> bool:
    if host in LOCAL_CLIENTS:
        return True
    if os.getenv("TRUST_DOCKER_BRIDGE", "").lower() in {"1", "true", "yes"}:
        try:
            return ipaddress.ip_address(host) in DOCKER_BRIDGE_NET
        except ValueError:
            return False
    return False
CSRF_TOKEN = secrets.token_urlsafe(32)  # new on every start; only our own pages contain it
SECURITY_HEADERS = {
    # No scripts at all; forms may only post back to this page; nobody may frame it.
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; "
                               "form-action 'self'; frame-ancestors 'none'",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
# Host check: blocks "DNS rebinding", where a web page tricks the browser into calling us.
_extra_hosts = [h.strip() for h in os.getenv("ALLOWED_HOSTS", "").split(",") if h.strip()]
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", *_extra_hosts])


@app.middleware("http")
async def local_only(request: Request, call_next):
    client = request.client.host if request.client else ""
    if not _is_allowed_client(client):
        return Response("Forbidden", status_code=403)
    response = await call_next(request)
    for name, value in SECURITY_HEADERS.items():
        response.headers[name] = value
    return response


# --- approvals run in a background thread; their progress lives here ---

@dataclass
class Run:
    state: str  # running | done | error
    message: str = ""


RUNS: dict[int, Run] = {}
RUNS_LOCK = threading.Lock()


def fetch_overview() -> tuple[list[tuple], list[tuple], list[tuple]]:
    """(plans waiting for a decision, newest plans, newest jobs)."""
    with get_connection() as conn:
        return list_waiting_plans(conn), list_plans(conn, 20), list_jobs(conn, 20)


def fetch_plan(plan_id: int) -> StoredPlan | None:
    with get_connection() as conn:
        return get_plan(conn, plan_id)


def publish(plan_id: int) -> StoredPlan:
    async def go() -> StoredPlan:
        async with McpHub(writes_approved=True) as hub:  # the only place writes are switched on
            return await approve_and_publish(plan_id, hub)
    return anyio.run(go)  # its own event loop in this thread, like the review_plan command


def run_approval(plan_id: int) -> None:
    try:
        published = publish(plan_id)
        result = Run("done", f"Draft PR opened: {published.pr_url or '(link not returned; check GitHub)'}")
    except PublishError as error:
        result = Run("error", f"NOT PUBLISHED: {error}")
    except Exception as error:
        log.error("approval_failed", extra={"extra_fields": {"plan_id": plan_id}})
        result = Run("error", f"NOT PUBLISHED: {describe(error)}")
    with RUNS_LOCK:
        RUNS[plan_id] = result


def start_approval(plan_id: int) -> bool:
    """Start one approval in the background. False if one is already running for this plan."""
    with RUNS_LOCK:
        if plan_id in RUNS and RUNS[plan_id].state == "running":
            return False
        RUNS[plan_id] = Run("running")
    threading.Thread(target=run_approval, args=(plan_id,), daemon=True).start()
    return True


def do_reject(plan_id: int) -> None:
    reject(plan_id)


# --- HTML (everything from the database is escaped: plan text comes from the model) ---

STYLE = """
body { font-family: system-ui, sans-serif; max-width: 980px; margin: 24px auto; padding: 0 16px; color: #1f2328; }
table { border-collapse: collapse; width: 100%; margin-bottom: 24px; }
th, td { text-align: left; padding: 6px 8px; border-bottom: 1px solid #d0d7de; font-size: 14px; }
pre { background: #f6f8fa; padding: 12px; overflow-x: auto; font-size: 13px; }
.note { padding: 10px 12px; border-radius: 6px; background: #f6f8fa; }
.error { background: #ffebe9; } .done { background: #dafbe1; } .waiting { background: #fff8c5; }
form { margin: 12px 0; } input[name=confirm] { width: 160px; } button { padding: 6px 14px; }
"""


def e(value: object) -> str:
    return html.escape(str(value), quote=True)


def page(title: str, body: str, refresh: int = 0) -> HTMLResponse:
    meta = f'<meta http-equiv="refresh" content="{int(refresh)}">' if refresh else ""
    return HTMLResponse(f"<!doctype html><html><head><meta charset='utf-8'>{meta}<title>{e(title)}</title>"
                        f"<style>{STYLE}</style></head><body>{body}</body></html>")


def message(text: str, status: int) -> HTMLResponse:
    response = page("Bug-fix agent", f"<p class='note error'>{e(text)}</p><p><a href='/'>Back</a></p>")
    response.status_code = status
    return response


def pr_link(url: str | None) -> str:
    if url and url.startswith("https://github.com/"):
        return f"<a href='{e(url)}' rel='noreferrer'>{e(url)}</a>"
    return ""


def plan_table(rows: list[tuple]) -> str:
    body = "".join(
        f"<tr><td><a href='/plans/{int(pid)}'>#{int(pid)}</a></td><td>{e(bug)}</td><td>{e(status)}</td>"
        f"<td>{e(path)}</td><td>{created:%Y-%m-%d %H:%M}</td><td>{pr_link(url)}</td></tr>"
        for pid, bug, status, path, created, url in rows
    )
    return ("<table><tr><th>Plan</th><th>Bug</th><th>Status</th><th>File</th><th>Created</th><th>PR</th></tr>"
            f"{body}</table>")


@app.get("/", response_class=HTMLResponse)
def overview() -> HTMLResponse:
    waiting, plans, jobs = fetch_overview()
    if waiting:
        waiting_html = (f"<p class='note waiting'>{len(waiting)} plan(s) wait for your decision. "
                        "Open one to read the fix, then approve or reject it.</p>" + plan_table(waiting))
    else:
        waiting_html = "<p class='note'>Nothing is waiting for you.</p>"
    job_rows = "".join(
        f"<tr><td>#{int(jid)}</td><td>{e(bug)}</td><td>{e(status)}</td><td>{e(tries)}</td>"
        f"<td>{f'#{int(plan)}' if plan else ''}</td><td>{created:%Y-%m-%d %H:%M}</td><td>{e((error or '')[:80])}</td></tr>"
        for jid, bug, status, tries, plan, created, error in jobs
    )
    title = f"({len(waiting)}) Bug-fix agent" if waiting else "Bug-fix agent"
    return page(title, f"""
<h1>Bug-fix agent</h1>
<p>Plans wait here for a developer. Approving runs the repo's tests in a locked container and opens a
<b>draft</b> pull request. The agent never merges. This page refreshes every 30 seconds.</p>
<h2>Waiting for you</h2>
{waiting_html}
<h2>All plans</h2>
{plan_table(plans)}
<h2>Jobs</h2>
<table><tr><th>Job</th><th>Bug</th><th>Status</th><th>Tries</th><th>Plan</th><th>Created</th><th>Note</th></tr>{job_rows}</table>
""", refresh=30)


@app.get("/plans/{plan_id}", response_class=HTMLResponse)
def plan_page(plan_id: int) -> HTMLResponse:
    plan = fetch_plan(plan_id)
    if plan is None:
        return message(f"Plan #{plan_id} does not exist.", 404)
    run = RUNS.get(plan_id)
    running = run is not None and run.state == "running"

    parts = [f"<p><a href='/'>All plans</a></p><h1>Plan #{plan.id} for bug {e(plan.bug_id)}: {e(plan.status)}</h1>",
             f"<p><code>{e(plan.file_path)}</code> :: <code>{e(plan.symbol)}</code> "
             f"(confidence: {e(plan.confidence)})</p>",
             f"<h2>Why</h2><p>{e(plan.explanation)}</p>"]
    if plan.test_summary:
        parts.append(f"<p><b>Tests:</b> {e(plan.test_summary)}</p>")
    if plan.pr_url:
        parts.append(f"<p><b>PR:</b> {pr_link(plan.pr_url)}</p>")
    if plan.publish_error:
        parts.append(f"<p class='note error'>{e(plan.publish_error)}</p>")
    if running:
        parts.append("<p class='note'>Approval running: checking the file on GitHub, running the tests in the "
                     "locked container, then opening the draft PR. This page refreshes every 5 seconds.</p>")
    elif run is not None:
        parts.append(f"<p class='note {e(run.state)}'>{e(run.message)}</p>")
    if plan.status == "proposed" and not running:
        parts.append(f"""
<form method="post" action="/plans/{plan.id}/approve">
  <input type="hidden" name="csrf" value="{e(CSRF_TOKEN)}">
  Type <code>approve {plan.id}</code> to open a DRAFT pull request:
  <input name="confirm" autocomplete="off" required> <button>Approve</button>
</form>
<form method="post" action="/plans/{plan.id}/reject">
  <input type="hidden" name="csrf" value="{e(CSRF_TOKEN)}"><button>Reject</button> (nothing is written to GitHub)
</form>""")
    parts.append(f"<h2>Change</h2><pre>{e(plan.diff)}</pre>")
    return page(f"Plan #{plan.id}", "".join(parts), refresh=5 if running else 0)


def csrf_ok(token: str) -> bool:
    return secrets.compare_digest(token.encode(), CSRF_TOKEN.encode())


@app.post("/plans/{plan_id}/approve")
async def approve(plan_id: int, csrf: Annotated[str, Form()] = "",
                  confirm: Annotated[str, Form()] = "") -> Response:
    if not csrf_ok(csrf):
        return Response("Forbidden", status_code=403)
    if confirm.strip() != f"approve {plan_id}":
        return message(f"Not approved: type exactly 'approve {plan_id}'. Nothing was changed.", 400)
    plan = await run_in_threadpool(fetch_plan, plan_id)
    if plan is None or plan.status != "proposed":
        return message(f"Plan #{plan_id} is not waiting for a decision.", 400)
    start_approval(plan_id)
    return RedirectResponse(f"/plans/{plan_id}", status_code=303)


@app.post("/plans/{plan_id}/reject")
async def reject_plan(plan_id: int, csrf: Annotated[str, Form()] = "") -> Response:
    if not csrf_ok(csrf):
        return Response("Forbidden", status_code=403)
    run = RUNS.get(plan_id)
    if run is not None and run.state == "running":
        return message(f"Plan #{plan_id} is being approved right now.", 400)
    try:
        await run_in_threadpool(do_reject, plan_id)
    except PublishError as error:
        return message(str(error), 400)
    with RUNS_LOCK:
        RUNS[plan_id] = Run("done", "Rejected. Nothing was written to GitHub.")
    return RedirectResponse(f"/plans/{plan_id}", status_code=303)