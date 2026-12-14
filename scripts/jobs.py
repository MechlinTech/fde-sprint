"""Day 16: see the job queue, and give a skipped or failed job one more try.

Usage:
  python -m scripts.jobs list
  python -m scripts.jobs retry 15
"""

import argparse

from app.agent.job_store import list_jobs, retry_job
from app.db import get_connection


def cmd_list(_: argparse.Namespace) -> None:
    with get_connection() as conn:
        rows = list_jobs(conn)
    if not rows:
        print("No jobs yet. Tag a test bug in Azure Boards to create one.")
    for job_id, bug_id, status, attempts, plan_id, created_at, last_error in rows:
        plan = f"plan #{plan_id}" if plan_id else ""
        note = (last_error or "")[:70]
        print(f"#{job_id:<4} bug {bug_id:<6} {status:<8} tries {attempts}  {created_at:%Y-%m-%d %H:%M}  {plan:<9} {note}")


def cmd_retry(args: argparse.Namespace) -> None:
    with get_connection() as conn:
        done = retry_job(conn, args.job_id)
    if not done:
        raise SystemExit(f"Job #{args.job_id} doesn't exist or isn't skipped/failed.")
    print(f"Job #{args.job_id} is queued again. The worker picks it up on its next check.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Bug-fix job queue")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list", help="newest jobs").set_defaults(run=cmd_list)
    retry = commands.add_parser("retry", help="queue a skipped or failed job again")
    retry.add_argument("job_id", type=int)
    retry.set_defaults(run=cmd_retry)
    args = parser.parse_args()
    args.run(args)


if __name__ == "__main__":
    main()