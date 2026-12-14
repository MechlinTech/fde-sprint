"""Day 16: the worker. Takes queued jobs one at a time and turns each into a saved plan.

The webhook only rang the doorbell. The worker re-reads the ticket itself and works only
on Bugs that carry the trigger tag. Nothing is written to GitHub or Azure Boards here:
a human still approves every plan with review_plan.
"""

import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from mcp.shared.exceptions import MCPError

from app.agent.analyze import AnalysisFailedError
from app.agent.hub import McpHub, ToolCallError
from app.agent.job_store import Job, claim_next_job, finish_job, requeue_job
from app.agent.locate import LocateFailedError, is_daily_limit
from app.agent.pipeline import FixPlan, plan_fix
from app.agent.plan_store import save_plan
from app.agent.propose import ProposeFailedError
from app.agent.tickets import TicketError, unwrap_untrusted
from app.config import Settings, get_settings
from app.db import get_connection

AGENT_FAILURES = (AnalysisFailedError, LocateFailedError, ProposeFailedError, TicketError)
MAX_ATTEMPTS = 3  # unexpected errors (network, server start-up) are retried this many times
TAG_FIELDS = ["System.WorkItemType", "System.Tags"]


def describe(error: BaseException) -> str:
    """Readable error text. Unwraps the ExceptionGroups that MCP's task groups put errors in."""
    while isinstance(error, BaseExceptionGroup) and len(error.exceptions) == 1:
        error = error.exceptions[0]
    if isinstance(error, BaseExceptionGroup):
        return "; ".join(describe(inner) for inner in error.exceptions)
    if isinstance(error, MCPError):
        return f"MCPError: {error.message}"
    return f"{type(error).__name__}: {error}"


@dataclass(frozen=True)
class Outcome:
    status: str  # planned | skipped | failed | requeued
    detail: str
    plan_id: int | None = None


def type_and_tags(raw_text: str) -> tuple[str | None, set[str]]:
    """Raw wit_work_item text -> (work item type, tags). Azure DevOps stores tags as 'a; b; c'."""
    try:
        data = json.loads(unwrap_untrusted(raw_text))
    except json.JSONDecodeError as error:
        raise TicketError(f"Work item response is not valid JSON: {error}") from error
    if not isinstance(data, dict):  # e.g. 'null' when the work item doesn't exist
        raise TicketError("work item not found (empty response)")
    fields = data.get("fields")
    if not isinstance(fields, dict):
        fields = {}
    tags = {tag.strip() for tag in str(fields.get("System.Tags") or "").split(";") if tag.strip()}
    return fields.get("System.WorkItemType"), tags


async def run_job(job: Job, hub: Any, settings: Settings, *,
                  plan: Callable = plan_fix) -> tuple[Outcome, FixPlan | None]:
    """Decide what to do with one job. Reads only; saving happens in process_next."""
    try:
        raw = await hub.call("ado", "wit_work_item", {
            "action": "get", "project": settings.ado_project, "id": job.bug_id, "fields": TAG_FIELDS,
        })
    except (ToolCallError, MCPError) as error:  # e.g. the work item doesn't exist
        return Outcome("skipped", f"ticket not readable: {describe(error)}"), None

    try:
        work_item_type, tags = type_and_tags(raw)
    except TicketError as error:
        return Outcome("skipped", f"ticket not readable: {error}"), None
    if work_item_type != "Bug":
        return Outcome("skipped", f"work item is a {work_item_type}, not a Bug"), None
    if settings.agent_trigger_tag not in tags:  # tags are case-sensitive in Azure DevOps
        return Outcome("skipped", f"no '{settings.agent_trigger_tag}' tag"), None

    try:
        fix_plan = await plan(job.bug_id, hub, settings)
    except AGENT_FAILURES as error:
        return Outcome("failed", describe(error)), None
    except Exception as error:
        if is_daily_limit(error):
            return Outcome("requeued", "Groq daily token limit reached"), None
        raise
    return Outcome("planned", "plan ready"), fix_plan


async def process_next(settings: Settings | None = None, *, hub_factory: Callable = McpHub,
                       connect: Callable = get_connection,
                       plan: Callable = plan_fix) -> tuple[Job, Outcome] | None:
    """Claim the oldest queued job, run it, record the outcome. None if the queue is empty."""
    settings = settings or get_settings()
    with connect() as conn:
        job = claim_next_job(conn)
    if job is None:
        return None

    fix_plan = None
    try:
        async with hub_factory(settings) as hub:  # read-only hub: writes are never switched on here
            outcome, fix_plan = await run_job(job, hub, settings, plan=plan)
    except Exception as error:  # MCP wraps errors in an ExceptionGroup: describe() unwraps it
        detail = describe(error)
        if is_daily_limit(detail):
            outcome = Outcome("requeued", "Groq daily token limit reached")
        else:
            outcome = Outcome("failed" if job.attempts >= MAX_ATTEMPTS else "requeued", detail)

    with connect() as conn:  # one transaction: the plan and the job outcome are saved together
        if outcome.status == "planned":
            plan_id = save_plan(conn, fix_plan, settings.github_base_branch, settings.openai_model)
            finish_job(conn, job.id, "planned", plan_id=plan_id)
            outcome = Outcome("planned", f"plan #{plan_id}", plan_id)
        elif outcome.status == "requeued":
            requeue_job(conn, job.id, outcome.detail)
        else:
            finish_job(conn, job.id, outcome.status, error=outcome.detail)
    return job, outcome