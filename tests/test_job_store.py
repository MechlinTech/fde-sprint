"""Tests for app/agent/job_store.py.

They use the dev Postgres and roll back everything they write (the `db` fixture
in conftest.py); they are skipped if the database or the jobs table is not there.
"""

import pytest

from app.agent.job_store import (
    claim_next_job, enqueue_job, finish_job, list_jobs, requeue_job, requeue_running_jobs, retry_job,
)

BUG = 990001  # far away from real ticket numbers


@pytest.fixture
def jobs_db(db):
    """The dev database with an empty queue (inside the test's transaction, rolled back after)."""
    exists = db.execute("SELECT to_regclass('bugfix_jobs')").fetchone()[0]
    if exists is None:
        pytest.skip("Run migrations first: python -m scripts.migrate")
    db.execute("UPDATE bugfix_jobs SET status = 'skipped' WHERE status = 'queued'")
    return db


def test_a_bug_is_queued_only_once(jobs_db):
    first = enqueue_job(jobs_db, BUG)
    again = enqueue_job(jobs_db, BUG)
    assert isinstance(first, int)
    assert again is None


def test_claim_takes_the_oldest_queued_job(jobs_db):
    first = enqueue_job(jobs_db, BUG)
    enqueue_job(jobs_db, BUG + 1)
    job = claim_next_job(jobs_db)
    assert (job.id, job.bug_id, job.attempts) == (first, BUG, 1)
    status = jobs_db.execute("SELECT status FROM bugfix_jobs WHERE id = %s", (first,)).fetchone()[0]
    assert status == "running"


def test_claim_returns_none_when_the_queue_is_empty(jobs_db):
    assert claim_next_job(jobs_db) is None


def test_a_running_job_finishes_once(jobs_db):
    enqueue_job(jobs_db, BUG)
    job = claim_next_job(jobs_db)
    assert finish_job(jobs_db, job.id, "skipped", error="no agent-ready tag") is True
    assert finish_job(jobs_db, job.id, "failed", error="again") is False
    status, error, finished = jobs_db.execute(
        "SELECT status, last_error, finished_at FROM bugfix_jobs WHERE id = %s", (job.id,)
    ).fetchone()
    assert (status, error) == ("skipped", "no agent-ready tag")
    assert finished is not None


def test_requeued_job_is_claimed_again_with_one_more_attempt(jobs_db):
    enqueue_job(jobs_db, BUG)
    job = claim_next_job(jobs_db)
    assert requeue_job(jobs_db, job.id, "rate limit") is True
    again = claim_next_job(jobs_db)
    assert (again.id, again.attempts) == (job.id, 2)


def test_unknown_final_status_is_refused():
    with pytest.raises(ValueError):
        finish_job(None, 1, "done")


@pytest.mark.parametrize("bad_id", [0, -5, True, "14137"])
def test_bad_bug_ids_are_refused_before_the_database(bad_id):
    with pytest.raises(ValueError):
        enqueue_job(None, bad_id)



# --- Day 16 part 2b ---

def test_retry_queues_a_failed_job_again(jobs_db):
    enqueue_job(jobs_db, BUG)
    job = claim_next_job(jobs_db)
    finish_job(jobs_db, job.id, "failed", error="boom")
    assert retry_job(jobs_db, job.id) is True
    again = claim_next_job(jobs_db)
    assert (again.id, again.attempts) == (job.id, 1)


def test_retry_refuses_queued_and_unknown_jobs(jobs_db):
    job_id = enqueue_job(jobs_db, BUG)
    assert retry_job(jobs_db, job_id) is False
    assert retry_job(jobs_db, -1) is False


def test_interrupted_running_jobs_are_queued_again(jobs_db):
    jobs_db.execute("UPDATE bugfix_jobs SET status = 'skipped' WHERE status = 'running'")
    enqueue_job(jobs_db, BUG)
    job = claim_next_job(jobs_db)
    assert requeue_running_jobs(jobs_db) == 1
    status = jobs_db.execute("SELECT status FROM bugfix_jobs WHERE id = %s", (job.id,)).fetchone()[0]
    assert status == "queued"


def test_list_shows_newest_first(jobs_db):
    first = enqueue_job(jobs_db, BUG)
    second = enqueue_job(jobs_db, BUG + 1)
    rows = list_jobs(jobs_db, limit=2)
    assert [row[0] for row in rows] == [second, first]        