"""Tests for app/review/web.py: the approval page. All fakes: no database, no GitHub."""

from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

import app.review.web as web
from app.agent.plan_store import StoredPlan
from app.agent.publish import PublishError

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)
LOCAL = ("127.0.0.1", 50000)


def make_plan(**changes):
    fields = dict(id=7, bug_id=14137, status="proposed", base_branch="bug-playground",
                  file_path="app/tools.py", symbol="GetOrderStatusArgs", base_sha256="x",
                  diff="-    pattern=r'^\\d{3}$',\n+    pattern=r'^\\d{4}$',\n", patched_content="",
                  explanation="Allow 4 digits.", confidence="high", created_at=NOW, decided_at=None)
    fields.update(changes)
    return StoredPlan(**fields)


@pytest.fixture
def fakes(monkeypatch):
    state = {"plan": make_plan(), "started": [], "rejected": []}
    monkeypatch.setattr(web, "fetch_plan", lambda plan_id: state["plan"] if plan_id == state["plan"].id else None)
    state["waiting"] = [(7, 14137, "proposed", "app/tools.py", NOW, None)]
    monkeypatch.setattr(web, "fetch_overview", lambda: (
        state["waiting"],
        [(7, 14137, "proposed", "app/tools.py", NOW, None),
         (6, 14099, "published", "app/search.py", NOW, "https://github.com/me/repo/pull/3")],
        [(15, 14073, "failed", 1, None, NOW, "LocateFailedError: no location")],
    ))
    monkeypatch.setattr(web, "start_approval", lambda plan_id: state["started"].append(plan_id) or True)
    monkeypatch.setattr(web, "do_reject", lambda plan_id: state["rejected"].append(plan_id))
    monkeypatch.setattr(web, "RUNS", {})
    return state


@pytest.fixture
def client(fakes):
    return TestClient(web.app, base_url="http://localhost:8790", client=LOCAL, follow_redirects=False)


def approve(client, plan_id=7, confirm="approve 7", csrf=None):
    return client.post(f"/plans/{plan_id}/approve",
                       data={"csrf": web.CSRF_TOKEN if csrf is None else csrf, "confirm": confirm})


# --- who may open the page ---

def test_overview_lists_plans_and_jobs(client):
    r = client.get("/")
    assert r.status_code == 200
    assert "#7" in r.text and "14137" in r.text and "LocateFailedError" in r.text
    assert "https://github.com/me/repo/pull/3" in r.text

def test_waiting_plans_are_shown_first_and_counted(client):
    r = client.get("/")
    assert r.text.index("Waiting for you") < r.text.index("All plans")
    assert "1 plan(s) wait for your decision" in r.text
    assert "<title>(1) Bug-fix agent</title>" in r.text
    assert 'http-equiv="refresh" content="30"' in r.text


def test_nothing_waiting_is_said_plainly(client, fakes):
    fakes["waiting"] = []
    r = client.get("/")
    assert "Nothing is waiting for you." in r.text
    assert "<title>Bug-fix agent</title>" in r.text

def test_security_headers_are_set(client):
    r = client.get("/")
    assert "default-src 'none'" in r.headers["content-security-policy"]
    assert r.headers["x-frame-options"] == "DENY"


def test_other_computers_are_refused(fakes):
    remote = TestClient(web.app, base_url="http://localhost:8790", client=("203.0.113.5", 40000))
    assert remote.get("/").status_code == 403


def test_foreign_host_header_is_refused(fakes):
    rebinding = TestClient(web.app, base_url="http://evil.example", client=LOCAL)
    assert rebinding.get("/").status_code == 400


# --- what the page shows ---

def test_model_text_is_escaped(client, fakes):
    fakes["plan"] = make_plan(explanation="<script>alert(1)</script>", diff="+ <img src=x onerror=alert(1)>")
    r = client.get("/plans/7")
    assert "<script>alert(1)</script>" not in r.text and "&lt;script&gt;" in r.text
    assert "<img src=x" not in r.text


def test_only_github_links_are_clickable(client, fakes):
    fakes["plan"] = make_plan(status="published", pr_url="javascript:alert(1)")
    r = client.get("/plans/7")
    assert "href='javascript" not in r.text


def test_proposed_plan_shows_the_buttons(client):
    r = client.get("/plans/7")
    assert "approve 7" in r.text and web.CSRF_TOKEN in r.text


def test_decided_plan_has_no_buttons(client, fakes):
    fakes["plan"] = make_plan(status="published")
    r = client.get("/plans/7")
    assert "action=\"/plans/7/approve\"" not in r.text


def test_unknown_plan_is_404(client):
    assert client.get("/plans/999").status_code == 404


def test_running_approval_refreshes_and_hides_buttons(client):
    web.RUNS[7] = web.Run("running")
    r = client.get("/plans/7")
    assert 'http-equiv="refresh" content="5"' in r.text
    assert "action=\"/plans/7/approve\"" not in r.text


# --- approving and rejecting ---

def test_approve_with_token_and_confirmation_starts_it(client, fakes):
    r = approve(client)
    assert r.status_code == 303 and r.headers["location"] == "/plans/7"
    assert fakes["started"] == [7]


@pytest.mark.parametrize("csrf", ["", "guessed-token"])
def test_approve_without_the_page_token_is_refused(client, fakes, csrf):
    assert approve(client, csrf=csrf).status_code == 403
    assert fakes["started"] == []


@pytest.mark.parametrize("confirm", ["", "approve", "approve 8", "APPROVE 7"])
def test_approve_needs_the_exact_confirmation(client, fakes, confirm):
    assert approve(client, confirm=confirm).status_code == 400
    assert fakes["started"] == []


def test_approve_refuses_a_decided_plan(client, fakes):
    fakes["plan"] = make_plan(status="rejected")
    assert approve(client).status_code == 400
    assert fakes["started"] == []


def test_reject_needs_the_token(client, fakes):
    assert client.post("/plans/7/reject", data={"csrf": "nope"}).status_code == 403
    assert fakes["rejected"] == []


def test_reject_works_and_is_reported(client, fakes):
    r = client.post("/plans/7/reject", data={"csrf": web.CSRF_TOKEN})
    assert r.status_code == 303 and fakes["rejected"] == [7]
    assert web.RUNS[7].message == "Rejected. Nothing was written to GitHub."


def test_reject_error_is_shown(client, monkeypatch):
    def already(plan_id):
        raise PublishError("Plan #7 does not exist or was already decided.")
    monkeypatch.setattr(web, "do_reject", already)
    r = client.post("/plans/7/reject", data={"csrf": web.CSRF_TOKEN})
    assert r.status_code == 400 and "already decided" in r.text


# --- the background approval itself ---

def test_run_approval_records_the_pr(monkeypatch):
    monkeypatch.setattr(web, "RUNS", {})
    monkeypatch.setattr(web, "publish", lambda plan_id: make_plan(status="published",
                                                                  pr_url="https://github.com/me/repo/pull/9"))
    web.run_approval(7)
    assert web.RUNS[7].state == "done" and "pull/9" in web.RUNS[7].message


def test_run_approval_records_a_refusal(monkeypatch):
    monkeypatch.setattr(web, "RUNS", {})

    def refuse(plan_id):
        raise PublishError("No PR for plan #7: tests failed")
    monkeypatch.setattr(web, "publish", refuse)
    web.run_approval(7)
    assert web.RUNS[7].state == "error" and "tests failed" in web.RUNS[7].message


def test_run_approval_unwraps_hub_errors(monkeypatch):
    monkeypatch.setattr(web, "RUNS", {})

    def broken(plan_id):
        raise ExceptionGroup("unhandled errors in a TaskGroup", [OSError("docker is not running")])
    monkeypatch.setattr(web, "publish", broken)
    web.run_approval(7)
    assert web.RUNS[7].message == "NOT PUBLISHED: OSError: docker is not running"


def test_only_one_approval_at_a_time(monkeypatch):
    monkeypatch.setattr(web, "RUNS", {7: web.Run("running")})
    assert web.start_approval(7) is False