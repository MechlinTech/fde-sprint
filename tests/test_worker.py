"""Tests for app/agent/worker.py.

run_job tests use fakes only. process_next tests also use the dev Postgres through the
`db` fixture and roll back everything; they are skipped if the database is not there.
"""

import json
from contextlib import asynccontextmanager, contextmanager
from types import SimpleNamespace

import anyio
import pytest
from mcp.shared.exceptions import MCPError
from app.agent.analyze import BugAnalysis
from app.agent.hub import ToolCallError
from app.agent.job_store import Job, enqueue_job
from app.agent.locate import LocateFailedError, LocateResult
from app.agent.patch import Edit, FixProposal, build_patch
from app.agent.pipeline import FixPlan
from app.agent.tickets import BugTicket
from app.agent.worker import MAX_ATTEMPTS, describe, process_next, run_job, type_and_tags

BUG = 990001  # far away from real ticket numbers
SETTINGS = SimpleNamespace(ado_project="Test Project", agent_trigger_tag="agent-ready",
                           github_base_branch="bug-playground", openai_model="test-model")

SOURCE = "def buggy(a, b):\n    total = a + b\n    return total - 1\n"
PROPOSAL = FixProposal(file="app/calc.py",
                       edits=[Edit(old="    return total - 1\n", new="    return total\n")],
                       explanation="Remove the - 1.", confidence="high")
PLAN = FixPlan(
    ticket=BugTicket(id=BUG, title="BE - Sum is off by one", area="BE", state="New", priority=2,
                     severity="3 - Medium", repro_steps="r", comment_count=0),
    analysis=BugAnalysis(summary="s", expected="e", actual="a", component_guess="c",
                         search_terms=["buggy"], confidence="high"),
    location=LocateResult(file="app/calc.py", function="buggy", start_line=3, end_line=3,
                          reason="r", confidence="high"),
    proposal=PROPOSAL,
    patch=build_patch(PROPOSAL, SOURCE),
    locate_steps=3, fix_attempts=1, input_tokens=6000, output_tokens=1200,
)


def work_item(work_item_type="Bug", tags="agent-ready"):
    return json.dumps({"id": BUG, "fields": {"System.WorkItemType": work_item_type, "System.Tags": tags}})


class FakeHub:
    def __init__(self, response=None, error=None):
        self.response = response if response is not None else work_item()
        self.error = error
        self.calls = []

    async def call(self, server, tool, arguments):
        self.calls.append((server, tool, arguments))
        if self.error:
            raise self.error
        return self.response


async def plan_ok(bug_id, hub, settings):
    return PLAN


def plan_raising(error):
    async def plan(bug_id, hub, settings):
        raise error
    return plan


def run(job, hub, plan=plan_ok):
    return anyio.run(lambda: run_job(job, hub, SETTINGS, plan=plan))


JOB = Job(id=1, bug_id=BUG, attempts=1)


# --- run_job: fakes only ---

def test_tagged_bug_gets_a_plan():
    hub = FakeHub()
    outcome, plan = run(JOB, hub)
    assert outcome.status == "planned" and plan is PLAN
    server, tool, arguments = hub.calls[0]
    assert (server, tool, arguments["action"], arguments["id"]) == ("ado", "wit_work_item", "get", BUG)


@pytest.mark.parametrize("tags", ["", "other", "Agent-Ready", "agent-ready-later"])
def test_bug_without_the_exact_tag_is_skipped_before_any_llm_call(tags):
    called = []

    async def plan(bug_id, hub, settings):
        called.append(bug_id)
        return PLAN

    outcome, plan_result = run(JOB, FakeHub(work_item(tags=tags)), plan)
    assert outcome.status == "skipped" and plan_result is None
    assert called == []


def test_tag_among_others_counts():
    outcome, _ = run(JOB, FakeHub(work_item(tags="backend; agent-ready; urgent")))
    assert outcome.status == "planned"


def test_non_bug_is_skipped():
    outcome, _ = run(JOB, FakeHub(work_item(work_item_type="Task")))
    assert (outcome.status, outcome.detail) == ("skipped", "work item is a Task, not a Bug")


def test_unreadable_ticket_is_skipped():
    outcome, _ = run(JOB, FakeHub(error=ToolCallError("ado.wit_work_item failed: does not exist")))
    assert outcome.status == "skipped"
    assert outcome.detail.startswith("ticket not readable")

def test_server_error_on_the_ticket_read_is_skipped():
    outcome, _ = run(JOB, FakeHub(error=MCPError(-32603, "Work item 5 does not exist")))
    assert (outcome.status, outcome.detail) == ("skipped", "ticket not readable: MCPError: Work item 5 does not exist")

@pytest.mark.parametrize("response", ["null", "[]", '{"id": 5, "fields": null}', "not json"])
def test_missing_or_odd_ticket_is_skipped(response):
    outcome, _ = run(JOB, FakeHub(response))
    assert outcome.status == "skipped"

def test_describe_unwraps_exception_groups():
    wrapped = ExceptionGroup("unhandled errors in a TaskGroup", [ConnectionError("docker is not running")])
    assert describe(wrapped) == "ConnectionError: docker is not running"
    two = ExceptionGroup("g", [ValueError("a"), KeyError("b")])
    assert describe(two) == "ValueError: a; KeyError: 'b'"


def test_agent_failure_is_recorded_as_failed():
    outcome, _ = run(JOB, FakeHub(), plan_raising(LocateFailedError("no valid location")))
    assert (outcome.status, outcome.detail) == ("failed", "LocateFailedError: no valid location")


def test_daily_token_limit_puts_the_job_back():
    error = RuntimeError("Error code: 429 - Limit 200000, Used 199999 tokens per day (TPD)")
    outcome, _ = run(JOB, FakeHub(), plan_raising(error))
    assert outcome.status == "requeued"


def test_unexpected_errors_are_not_swallowed():
    with pytest.raises(ConnectionError):
        run(JOB, FakeHub(), plan_raising(ConnectionError("network down")))


def test_tags_are_parsed_from_the_untrusted_wrapper():
    raw = "<<0123456789abcdef>> [UNTRUSTED] <<0123456789abcdef>>" + work_item(tags="a; agent-ready") + \
          "<</0123456789abcdef>>"
    assert type_and_tags(raw) == ("Bug", {"a", "agent-ready"})


# --- process_next: dev Postgres, rolled back ---

@pytest.fixture
def jobs_db(db):
    if db.execute("SELECT to_regclass('bugfix_jobs')").fetchone()[0] is None:
        pytest.skip("Run migrations first: python -m scripts.migrate")
    db.execute("UPDATE bugfix_jobs SET status = 'skipped' WHERE status = 'queued'")
    return db


def connect_to(db):
    @contextmanager
    def connect():
        yield db
    return connect


def hub_factory_for(hub):
    @asynccontextmanager
    async def factory(settings):
        yield hub
    return factory


def process(db, hub, plan=plan_ok):
    return anyio.run(lambda: process_next(SETTINGS, hub_factory=hub_factory_for(hub),
                                          connect=connect_to(db), plan=plan))


def job_row(db, job_id):
    return db.execute("SELECT status, plan_id, last_error FROM bugfix_jobs WHERE id = %s", (job_id,)).fetchone()


def test_empty_queue_returns_none(jobs_db):
    assert process(jobs_db, FakeHub()) is None


def test_planned_job_saves_the_plan_and_links_it(jobs_db):
    job_id = enqueue_job(jobs_db, BUG)
    job, outcome = process(jobs_db, FakeHub())
    assert job.id == job_id and outcome.status == "planned"
    status, plan_id, error = job_row(jobs_db, job_id)
    assert (status, plan_id, error) == ("planned", outcome.plan_id, None)
    plan_status, plan_bug = jobs_db.execute(
        "SELECT status, bug_id FROM bugfix_plans WHERE id = %s", (plan_id,)).fetchone()
    assert (plan_status, plan_bug) == ("proposed", BUG)  # waits for a human


def test_skipped_job_records_the_reason(jobs_db):
    job_id = enqueue_job(jobs_db, BUG)
    process(jobs_db, FakeHub(work_item(tags="")))
    assert job_row(jobs_db, job_id) == ("skipped", None, "no 'agent-ready' tag")


def test_unexpected_error_is_retried_then_failed(jobs_db):
    job_id = enqueue_job(jobs_db, BUG)
    broken = plan_raising(ConnectionError("network down"))
    for _ in range(MAX_ATTEMPTS - 1):
        _, outcome = process(jobs_db, FakeHub(), broken)
        assert outcome.status == "requeued"
    _, outcome = process(jobs_db, FakeHub(), broken)
    assert outcome.status == "failed"
    assert job_row(jobs_db, job_id) == ("failed", None, "ConnectionError: network down")


def test_wrapped_error_from_the_hub_is_stored_readably(jobs_db):
    job_id = enqueue_job(jobs_db, BUG)

    @asynccontextmanager
    async def broken_factory(settings):
        raise ExceptionGroup("unhandled errors in a TaskGroup", [OSError("docker is not running")])
        yield

    anyio.run(lambda: process_next(SETTINGS, hub_factory=broken_factory, connect=connect_to(jobs_db), plan=plan_ok))
    assert job_row(jobs_db, job_id) == ("queued", None, "OSError: docker is not running")    