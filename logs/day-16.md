# Day 16 — Automatic trigger: webhook, jobs, worker
**Date:** Tue 8 to Mon 14 Dec 2026  **Status:** Green (trigger works end to end on the laptop)

## What I did
- Webhook receiver with Basic auth; takes only the work item ID ("doorbell")
- Jobs table (one job per bug) and a worker that re-checks the tag and runs the existing plan step
- Cloudflare quick tunnel and Azure DevOps service hook ("Tags" changed, Bugs only)
- Real run: bug 14137 tagged → job → plan #191 → approved → draft PR #7
- Found and cleaned up malicious commits pushed to `main` (see `docs/security.md`)

## Concepts I learned
- Webhooks vs polling; why a payload without a signature is only a doorbell
- Idempotency: unique job per bug, duplicates ignored, `FOR UPDATE SKIP LOCKED`
- Azure DevOps access levels: Stakeholders can't create tags; service hook permissions
- ExceptionGroups from task groups hide the real error until you unwrap them

## Next
Approval web page, one-command start, and a host that runs 24/7.