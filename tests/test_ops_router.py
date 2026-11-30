import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from apps.api import ops_router
from apps.api.main import app
from security.internal_auth import TrustedIdentity

OPS_DIR = Path(__file__).resolve().parents[2] / "deploy" / "ops"
pytestmark = pytest.mark.skipif(
    not (OPS_DIR / "ops_cli.py").is_file(),
    reason="deployment control plane is external to this repository",
)


class FakeRemote:
    host = "test-host"

    def __init__(self):
        self.commands = []

    def run(self, command, timeout=60):
        self.commands.append(command)
        if "docker inspect --format '{{.State.Status}}'" in command:
            return 0, "running\n", ""
        if command.startswith("docker inspect --format '{{if .State.Health}}"):
            return 0, "healthy\n", ""
        return 0, "", ""

    def close(self):
        pass


@pytest.fixture
def ops_client(monkeypatch):
    sys.path.insert(0, str(OPS_DIR))
    import ops_cli

    remote = FakeRemote()
    monkeypatch.setenv("OPS_MODULE_DIR", str(OPS_DIR))
    monkeypatch.setenv("OPS_CATALOG_PATH", str(OPS_DIR / "service_catalog.json"))
    monkeypatch.setattr(ops_cli, "Remote", lambda **kwargs: remote)
    monkeypatch.setattr(
        ops_router,
        "trusted_identity",
        lambda request: TrustedIdentity("platform-agent", "tenant", "user", "admin"),
    )
    return TestClient(app), remote


def test_ops_catalog_is_available(ops_client):
    client, _ = ops_client
    response = client.get("/ops/catalog")
    assert response.status_code == 200
    assert response.json()["version"] == 1
    assert "platform-agent" in response.json()["services"]


def test_ops_status_uses_real_catalog(ops_client):
    client, _ = ops_client
    response = client.get("/ops/status", params={"profile": "agent"})
    assert response.status_code == 200
    records = response.json()["services"]
    assert len(records) == 16
    assert all(record["health"] == "UP" for record in records)


def test_ops_dry_run_does_not_execute(ops_client):
    client, remote = ops_client
    response = client.post("/ops/actions", json={"action": "RESTART", "profile": "agent"})
    assert response.status_code == 200
    assert response.json()["applied"] is False
    assert remote.commands == []


def test_ops_apply_restart_waits_for_health(ops_client):
    client, remote = ops_client
    response = client.post(
        "/ops/actions",
        json={"action": "RESTART", "services": ["web"], "apply": True},
    )
    assert response.status_code == 200
    assert response.json()["applied"] is True
    assert "docker restart scm-web" in remote.commands


def test_ops_rejects_unknown_profile(ops_client):
    client, _ = ops_client
    response = client.post("/ops/actions", json={"action": "START", "profile": "missing"})
    assert response.status_code == 422


def test_ops_deploy_dry_run_contains_rollback_plan(ops_client):
    client, remote = ops_client
    response = client.post(
        "/ops/actions",
        json={
            "action": "DEPLOY_IMAGE",
            "service": "gateway",
            "image": "gateway:test",
            "apply": False,
        },
    )
    assert response.status_code == 200
    output = "\n".join(response.json()["output"])
    assert "DRY-RUN deploy-image" in output
    assert "rollback" in output
    assert remote.commands == []
