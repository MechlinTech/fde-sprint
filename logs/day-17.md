# Day 17 — Approval page and hosting choice
**Date:** Tue 15 Dec 2026  **Status:** Yellow (server waits for the cloud account)

## What I did
- Local approval page: "Waiting for you", plan details with diff, Approve and Reject buttons
- `python -m scripts.run_all` starts receiver, worker and approval page together
- Compared hosts: Render and Vercel can't run the worker; chose an Oracle Always Free Arm server

## Concepts I learned
- Web security basics: CSRF tokens, Host checks against DNS rebinding, CSP, escaping untrusted text
- Why a web server's event loop and child processes need care on Windows
- Free tiers: what "spins down", what has no free plan, and why Docker-in-a-host matters

## Next
Create the server, deploy with fresh credentials, fixed HTTPS address, end-to-end test.