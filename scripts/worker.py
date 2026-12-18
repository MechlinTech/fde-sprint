"""Day 16: run queued bug-fix jobs one by one. Read-only: every plan waits for a human.

Usage:
  python -m scripts.worker          # keep running, check the queue every 15 seconds (Ctrl+C to stop)
  python -m scripts.worker --once   # process at most one job, then exit
"""

import argparse
import time

import anyio

from app.agent.job_store import requeue_running_jobs
from app.agent.worker import process_next
from app.db import get_connection

import utils.transport
import utils.session
POLL_SECONDS = 15
RETRY_DELAY_SECONDS = 300  # after a rate limit or an infrastructure error


def run(once: bool) -> None:
    with get_connection() as conn:
        interrupted = requeue_running_jobs(conn)
    if interrupted:
        print(f"Put {interrupted} interrupted job(s) back in the queue.")
    print("Worker started. Plans are only saved: nothing is written to GitHub or Azure Boards.")

    while True:
        result = anyio.run(process_next)
        if result is None:
            if once:
                print("The queue is empty.")
                return
            time.sleep(POLL_SECONDS)
            continue

        job, outcome = result
        print(f"Job #{job.id} (bug {job.bug_id}, attempt {job.attempts}): {outcome.status} - {outcome.detail}")
        if outcome.plan_id is not None:
            print(f"  Review it: python -m scripts.review_plan show {outcome.plan_id}")
        if once:
            return
        if outcome.status == "requeued":
            print(f"  Trying again in {RETRY_DELAY_SECONDS // 60} minutes.")
            time.sleep(RETRY_DELAY_SECONDS)


def main() -> None:
    parser = argparse.ArgumentParser(description="Turn queued bug-fix jobs into plans")
    parser.add_argument("--once", action="store_true", help="process at most one job, then exit")
    args = parser.parse_args()
    try:
        run(args.once)
    except KeyboardInterrupt:
        print("\nWorker stopped. A job that was running is queued again at the next start.")


if __name__ == "__main__":
    main()