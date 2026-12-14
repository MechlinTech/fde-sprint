"""Save and load bug-fix plans (Postgres), so an approval uses exactly the reviewed diff."""

import hashlib
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import psycopg
from psycopg.rows import class_row
from psycopg.types.json import Jsonb

from app.agent import locate, propose
from app.agent.pipeline import FixPlan

PROMPT_VERSIONS = {"analyze": "v1", "locate": locate.PROMPT_VERSION, "propose": propose.PROMPT_VERSION}

INSERT_SQL = """
INSERT INTO bugfix_plans (
    bug_id, base_branch, file_path, symbol, base_sha256, diff, patched_content,
    explanation, confidence, model, prompt_versions, input_tokens, output_tokens
) VALUES (
    %(bug_id)s, %(base_branch)s, %(file_path)s, %(symbol)s, %(base_sha256)s, %(diff)s, %(patched_content)s,
    %(explanation)s, %(confidence)s, %(model)s, %(prompt_versions)s, %(input_tokens)s, %(output_tokens)s
) RETURNING id
"""

SELECT_SQL = """
SELECT id, bug_id, status, base_branch, file_path, symbol, base_sha256, diff, patched_content,
       explanation, confidence, created_at, decided_at, branch, pr_url, publish_error, test_summary
FROM bugfix_plans WHERE id = %s
"""

LIST_SQL = """
SELECT id, bug_id, status, file_path, created_at, pr_url
FROM bugfix_plans ORDER BY id DESC LIMIT %s
"""


# Plans that wait for a developer, oldest first, however old they are.
WAITING_SQL = """
SELECT id, bug_id, status, file_path, created_at, pr_url
FROM bugfix_plans WHERE status = 'proposed' ORDER BY id
"""

PUBLISHED_SQL = """
UPDATE bugfix_plans SET status = 'published', branch = %s, pr_url = %s
WHERE id = %s AND status = 'approved'
"""
TEST_SUMMARY_SQL = """
UPDATE bugfix_plans SET test_summary = %s WHERE id = %s
"""

FAILED_SQL = """
UPDATE bugfix_plans SET status = 'failed', publish_error = %s
WHERE id = %s AND status = 'approved'
"""

# Only a 'proposed' plan can be decided, and only once.
DECIDE_SQL = """
UPDATE bugfix_plans SET status = %s, decided_at = now()
WHERE id = %s AND status = 'proposed'
RETURNING id
"""


@dataclass(frozen=True)
class StoredPlan:
    id: int
    bug_id: int
    status: str
    base_branch: str
    file_path: str
    symbol: str
    base_sha256: str
    diff: str
    patched_content: str
    explanation: str
    confidence: str
    created_at: datetime
    decided_at: datetime | None
    branch: str | None = None
    pr_url: str | None = None
    publish_error: str | None = None
    test_summary: str | None = None


def sha256_text(text: str) -> str:
    """Fingerprint of a file's exact text. Any change on GitHub gives a different value."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def plan_row(plan: FixPlan, base_branch: str, model: str) -> dict[str, Any]:
    """What we store: the code change and metadata only - no ticket text, no names."""
    return {
        "bug_id": plan.ticket.id,
        "base_branch": base_branch,
        "file_path": plan.patch.file,
        "symbol": plan.location.function,
        "base_sha256": sha256_text(plan.patch.before),
        "diff": plan.patch.diff,
        "patched_content": plan.patch.after,
        "explanation": plan.proposal.explanation,
        "confidence": plan.proposal.confidence,
        "model": model,
        "prompt_versions": PROMPT_VERSIONS,
        "input_tokens": plan.input_tokens,
        "output_tokens": plan.output_tokens,
    }


def save_plan(conn: psycopg.Connection, plan: FixPlan, base_branch: str, model: str) -> int:
    row = plan_row(plan, base_branch, model)
    row["prompt_versions"] = Jsonb(row["prompt_versions"])
    return conn.execute(INSERT_SQL, row).fetchone()[0]


def get_plan(conn: psycopg.Connection, plan_id: int) -> StoredPlan | None:
    with conn.cursor(row_factory=class_row(StoredPlan)) as cursor:
        return cursor.execute(SELECT_SQL, (plan_id,)).fetchone()


def decide_plan(conn: psycopg.Connection, plan_id: int, status: str) -> bool:
    """Mark a proposed plan approved or rejected. False if it doesn't exist or was already decided."""
    if status not in ("approved", "rejected"):
        raise ValueError(f"Unknown decision: {status}")
    return conn.execute(DECIDE_SQL, (status, plan_id)).fetchone() is not None


def list_plans(conn: psycopg.Connection, limit: int = 10) -> list[tuple]:
    """Newest plans first: (id, bug_id, status, file_path, created_at, pr_url)."""
    return conn.execute(LIST_SQL, (limit,)).fetchall()

def list_waiting_plans(conn: psycopg.Connection) -> list[tuple]:
    """Plans still 'proposed', oldest first: same columns as list_plans."""
    return conn.execute(WAITING_SQL).fetchall()


def record_published(conn: psycopg.Connection, plan_id: int, branch: str, pr_url: str | None) -> None:
    conn.execute(PUBLISHED_SQL, (branch, pr_url, plan_id))


def record_failed(conn: psycopg.Connection, plan_id: int, error: str) -> None:
    conn.execute(FAILED_SQL, (error[:500], plan_id))



def record_test_summary(conn: psycopg.Connection, plan_id: int, summary: str) -> None:
    conn.execute(TEST_SUMMARY_SQL, (summary[:500], plan_id))    