"""Day 18: the deployment files keep the safety rules (no code from pull requests on the company
server, nothing but the receiver reachable, no secrets in images)."""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
COMPOSE = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
WORKFLOW = yaml.safe_load((ROOT / ".github" / "workflows" / "deploy.yml").read_text(encoding="utf-8"))
SERVICES = COMPOSE["services"]


def test_deploy_never_runs_for_pull_requests():
    triggers = WORKFLOW.get(True) or WORKFLOW.get("on")  # YAML reads the key `on` as True
    assert set(triggers) == {"push", "workflow_dispatch"}
    assert triggers["push"]["branches"] == ["main"]


def test_deploy_runs_only_in_the_real_repository_with_read_only_token():
    job = WORKFLOW["jobs"]["deploy"]
    assert job["if"] == "github.repository == 'MechlinTech/fde-sprint'"
    assert "self-hosted" in job["runs-on"]
    assert WORKFLOW["permissions"] == {"contents": "read"}


def test_deploy_deletes_the_env_file_even_after_a_failure():
    last = WORKFLOW["jobs"]["deploy"]["steps"][-1]
    assert last["if"] == "always()" and "rm -f .env" in last["run"]


def test_local_compose_still_starts_only_the_database():
    assert "profiles" not in SERVICES["db"]
    for name in ("migrate", "receiver", "approvals", "worker"):
        assert SERVICES[name]["profiles"] == ["app"], name


def test_everything_listens_on_this_machine_only():
    assert SERVICES["db"]["ports"] == ["127.0.0.1:5433:5432"]
    for name in ("receiver", "approvals"):
        command = SERVICES[name]["command"]
        assert command[command.index("--host") + 1] == "127.0.0.1", name


def test_only_worker_and_approvals_get_docker_access():
    assert "volumes" not in SERVICES["receiver"]
    for name in ("worker", "approvals"):
        volumes = SERVICES[name]["volumes"]
        assert "/var/run/docker.sock:/var/run/docker.sock" in volumes
        # clones must have the same path inside the container and on the server
        assert "/var/lib/fde-agent/tmp:/var/lib/fde-agent/tmp" in volumes
        assert SERVICES[name]["environment"]["TMPDIR"] == "/var/lib/fde-agent/tmp"


def test_secrets_never_go_into_the_image():
    rules = [line.strip() for line in (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
             if line.strip() and not line.startswith("#")]
    assert rules[0] == "*"  # allowlist: everything is excluded unless listed
    allowed = {rule[1:] for rule in rules if rule.startswith("!")}
    assert allowed == {"requirements.txt", "app/", "scripts/", "migrations/"}
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "COPY . " not in dockerfile and ".env" not in dockerfile