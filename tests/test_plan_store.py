"""Tests for app/agent/plan_store.py.

The row tests need nothing. The database tests use the dev Postgres and roll back
everything they write; they are skipped if the database or the table is not there.
"""

from dataclasses import replace

import psycopg
import pytest

from app.agent.analyze import BugAnalysis
from app.agent.locate import LocateResult
from app.agent.patch import Edit, FixProposal, build_patch
from app.agent.pipeline import FixPlan
from app.agent.plan_store import (
    decide_plan, get_plan, list_waiting_plans, plan_row, save_plan, sha256_text,
)
from app.agent.tickets import BugTicket

SOURCE = "def buggy(a, b):\r\n    total = a + b\r\n    return total - 1\r\n"
TICKET = BugTicket(id=7, title="BE - Sum is off by one", area="BE", state="New", priority=2,
                   severity="3 - Medium", repro_steps="SECRET-REPRO-TEXT", comment_count=0)
PROPOSAL = FixProposal(file="app/calc.py",
                       edits=[Edit(old="    return total - 1\n", new="    return total\n")],
                       explanation="Remove the - 1.", confidence="high")
PLAN = FixPlan(
    ticket=TICKET,
    analysis=BugAnalysis(summary="s", expected="e", actual="a", component_guess="c",
                         search_terms=["buggy"], confidence="high"),
    location=LocateResult(file="app/calc.py", function="buggy", start_line=3, end_line=3,
                          reason="r", confidence="high"),
    proposal=PROPOSAL,
    patch=build_patch(PROPOSAL, SOURCE),
    locate_steps=3, fix_attempts=1, input_tokens=6000, output_tokens=1200,
)


def test_row_has_fingerprint_of_the_original_file():
    row = plan_row(PLAN, "bug-playground", "test-model")
    assert row["base_sha256"] == sha256_text(SOURCE)
    assert row["patched_content"] == SOURCE.replace("total - 1", "total")  # CRLF kept
    assert row["prompt_versions"] == {"analyze": "v1", "locate": "v2", "propose": "v1"}


def test_row_contains_no_ticket_text():
    row = plan_row(PLAN, "bug-playground", "test-model")
    assert "SECRET-REPRO-TEXT" not in str(row)
    assert TICKET.title not in str(row)


def test_fingerprint_changes_when_the_file_changes():
    assert sha256_text("a = 1\n") != sha256_text("a = 1\r\n")



def test_save_and_load_round_trip(db):
    plan_id = save_plan(db, PLAN, "bug-playground", "test-model")
    stored = get_plan(db, plan_id)
    assert stored.status == "proposed"
    assert stored.diff == PLAN.patch.diff
    assert stored.patched_content == PLAN.patch.after  # exact text, CRLF included
    assert stored.decided_at is None


def test_a_plan_can_be_decided_only_once(db):
    plan_id = save_plan(db, PLAN, "bug-playground", "test-model")
    assert decide_plan(db, plan_id, "rejected") is True
    assert decide_plan(db, plan_id, "approved") is False  # a rejected plan stays rejected
    assert get_plan(db, plan_id).status == "rejected"


def test_unknown_plan_cannot_be_decided(db):
    assert decide_plan(db, 999_999_999, "approved") is False
    assert get_plan(db, 999_999_999) is None


def test_database_refuses_files_outside_app(db):
    bad = replace(PLAN, patch=replace(PLAN.patch, file="tests/test_calc.py"))
    with pytest.raises(psycopg.errors.CheckViolation):
        save_plan(db, bad, "bug-playground", "test-model")


def test_waiting_list_holds_only_undecided_plans(db):
    waiting_id = save_plan(db, PLAN, "bug-playground", "test-model")
    decided_id = save_plan(db, PLAN, "bug-playground", "test-model")
    decide_plan(db, decided_id, "rejected")
    ids = [row[0] for row in list_waiting_plans(db)]
    assert waiting_id in ids and decided_id not in ids        