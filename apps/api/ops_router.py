"""Signed operations API backed by the deployment control plane."""
from __future__ import annotations

import contextlib
import importlib
import io
import os
import sys
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from security.internal_auth import TrustedIdentity, trusted_identity


class OpsActionRequest(BaseModel):
    action: Literal["START", "STOP", "RESTART", "DEPLOY_IMAGE", "ROLLBACK"]
    profile: str | None = Field(default=None, max_length=64)
    services: list[str] | None = Field(default=None, max_length=32)
    service: str | None = Field(default=None, max_length=64)
    image: str | None = Field(default=None, max_length=512)
    apply: bool = False


def _signed_identity(request: Request) -> TrustedIdentity:
    identity = trusted_identity(request)
    if identity is None:
        raise HTTPException(status_code=401, detail="trusted identity required")
    return identity


def _ops_module():
    module_dir = Path(os.getenv("OPS_MODULE_DIR", "/ops"))
    if str(module_dir) not in sys.path:
        sys.path.insert(0, str(module_dir))
    try:
        return importlib.import_module("ops_cli")
    except ImportError as exc:
        raise HTTPException(status_code=503, detail="ops control plane unavailable") from exc


def _catalog(ops_cli):
    path = Path(os.getenv("OPS_CATALOG_PATH", str(Path(os.getenv("OPS_MODULE_DIR", "/ops")) / "service_catalog.json")))
    try:
        return ops_cli.load_catalog(path)
    except ops_cli.CatalogError as exc:
        raise HTTPException(status_code=503, detail="ops catalog is invalid") from exc


def _remote(ops_cli):
    try:
        return ops_cli.Remote(
            host=os.getenv("OPS_SSH_HOST", "host.docker.internal"),
            user=os.getenv("OPS_SSH_USER", "root"),
            password=os.getenv("OPS_SSH_PASSWORD"),
            key_filename=os.getenv("OPS_SSH_KEY"),
            known_hosts=os.getenv("OPS_KNOWN_HOSTS", "/ops/known_hosts"),
            trust_new_host=os.getenv("OPS_TRUST_NEW_HOST", "").lower() in {"1", "true", "yes"},
        )
    except ops_cli.RemoteError as exc:
        raise HTTPException(status_code=502, detail="ops SSH connection failed") from exc


def _execute(action, profile=None, services=None, service=None, image=None, apply=False):
    ops_cli = _ops_module()
    catalog = _catalog(ops_cli)
    remote = _remote(ops_cli)
    try:
        ops = ops_cli.Ops(
            catalog,
            remote,
            ops_cli.AuditLog(Path(os.getenv("OPS_AUDIT_PATH", "/tmp/cognora-ops-audit.jsonl"))),
            apply=apply,
        )
        output = io.StringIO()
        if action == "STATUS":
            selected = ops.resolve_services(profile, services)
            records = []
            for name in selected:
                state = ops.state(name)
                records.append({
                    "name": name,
                    "container": catalog["services"][name]["container"],
                    "state": state,
                    "health": "UP" if state == "running" and ops.healthy(name) else "DOWN",
                })
            return {"applied": False, "services": records, "output": []}
        with contextlib.redirect_stdout(output):
            if action in {"START", "STOP", "RESTART"}:
                selected = ops.resolve_services(profile, services)
                getattr(ops, action.lower())(selected)
            else:
                if not service or not image:
                    raise ops_cli.CatalogError("service and image are required")
                ops.deploy_image(service, image)
        return {"applied": apply, "services": [], "output": output.getvalue().splitlines()}
    except ops_cli.CatalogError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except ops_cli.RemoteError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    finally:
        remote.close()


def create_ops_router() -> APIRouter:
    router = APIRouter(prefix="/ops", tags=["ops"])

    @router.get("/catalog")
    def catalog(identity: Annotated[TrustedIdentity, Depends(_signed_identity)]):
        return _catalog(_ops_module())

    @router.get("/status")
    def status(
        identity: Annotated[TrustedIdentity, Depends(_signed_identity)],
        profile: str = Query(default="agent", max_length=64),
    ):
        return _execute("STATUS", profile=profile, apply=False)

    @router.post("/actions")
    def action(
        payload: OpsActionRequest,
        identity: Annotated[TrustedIdentity, Depends(_signed_identity)],
    ):
        if payload.action == "STATUS":
            return _execute("STATUS", profile=payload.profile, services=payload.services, apply=False)
        return _execute(
            payload.action,
            profile=payload.profile,
            services=payload.services,
            service=payload.service,
            image=payload.image,
            apply=payload.apply,
        )

    return router
