"""Day 17: start the agent's three services with one command, stop them with one Ctrl+C.

  receiver   http://127.0.0.1:8787  public only through the tunnel, never anything else
  approvals  http://127.0.0.1:8790  open it in your browser; never put a tunnel in front of it
  worker     checks the job queue every 15 seconds

Postgres (docker compose up -d) and the tunnel are started separately.

Usage: python -m scripts.run_all
"""

import subprocess
import sys
import time

SERVICES = {
    "receiver": [sys.executable, "-m", "uvicorn", "app.webhook.receiver:app",
                 "--host", "127.0.0.1", "--port", "8787", "--env-file", ".env"],
    "approvals": [sys.executable, "-m", "uvicorn", "app.review.web:app",
                  "--host", "127.0.0.1", "--port", "8790"],
    "worker": [sys.executable, "-m", "scripts.worker"],
}


def stop(processes: dict[str, subprocess.Popen]) -> None:
    for process in processes.values():
        if process.poll() is None:
            process.terminate()
    deadline = time.monotonic() + 10
    for process in processes.values():
        try:
            process.wait(timeout=max(0.1, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            process.kill()


def main() -> int:
    processes: dict[str, subprocess.Popen] = {}
    try:
        for name, command in SERVICES.items():
            processes[name] = subprocess.Popen(command)
            print(f"started {name} (pid {processes[name].pid})")
        print("Approvals page: http://127.0.0.1:8790   Press Ctrl+C to stop everything.")
        while True:
            for name, process in processes.items():
                code = process.poll()
                if code is not None:
                    print(f"{name} stopped (exit code {code}), so the others are stopped too.")
                    return 1
            time.sleep(1)
    except KeyboardInterrupt:
        print("\nStopping...")
        return 0
    finally:
        stop(processes)
        print("Everything stopped.")


if __name__ == "__main__":
    sys.exit(main())