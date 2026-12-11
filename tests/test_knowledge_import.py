"""知识库导入链路：抽取 → 暂存 → 预览 → 异步入库。

全部离线：解析库缺失时只断言错误契约，不做网络/模型调用。
"""
from __future__ import annotations

import threading
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from apps.api.knowledge_router import _signed_identity, create_knowledge_router
from knowledge.extract import (
    EmptyDocument,
    ExtractionUnavailable,
    UnsupportedFormat,
    _missing,
    extract_text,
    normalize_text,
)
from knowledge.imports import (
    ImportDocument,
    KnowledgeImporter,
    default_document_id,
)
from security.internal_auth import TrustedIdentity, max_body_bytes_for

ADMIN = TrustedIdentity(app_id="app", tenant_id="t1", user_id="u1", role="admin")


class FakeService:
    """替代 KnowledgeService：只记录调用，按 permission 模拟拒绝。"""

    def __init__(self) -> None:
        self.calls: list[dict] = []

    def add_document(self, *, document_id, version, department, permission, text, tenant_id, role):
        self.calls.append({
            "document_id": document_id, "version": version, "department": department,
            "permission": permission, "tenant_id": tenant_id, "role": role,
            "characters": len(text),
        })
        if permission == "admin" and role != "admin":
            raise PermissionError("role cannot write this permission")
        return {"chunk_count": max(1, len(text) // 500 + 1)}


@pytest.fixture()
def api():
    service = FakeService()
    app = FastAPI()
    app.include_router(create_knowledge_router(lambda: service))
    app.dependency_overrides[_signed_identity] = lambda: ADMIN
    client = TestClient(app)
    try:
        yield client, service, app
    finally:
        app.dependency_overrides.clear()


def _wait(client: TestClient, job_id: str, timeout: float = 5.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        body = client.get(f"/knowledge/imports/{job_id}").json()
        if body["status"] in ("succeeded", "partial", "failed"):
            return body
        time.sleep(0.02)
    raise AssertionError("import job did not reach a terminal status")


def _upload_many(client: TestClient, files: list[tuple[str, bytes, str]]):
    return client.post(
        "/knowledge/documents/upload",
        files=[("files", spec) for spec in files],
    )


def _upload(client: TestClient, name: str, content: bytes, content_type: str = "text/markdown"):
    return client.post(
        "/knowledge/documents/upload",
        files=[("files", (name, content, content_type))],
    )


def _upload_one(client: TestClient, name: str, content: bytes, content_type: str = "text/markdown"):
    response = _upload(client, name, content, content_type)
    assert response.status_code == 201, response.text
    return response.json()["items"][0]


class TestExtraction:
    def test_markdown_is_normalized(self):
        result = extract_text("ops.md", b"# Runbook\r\n\r\n\r\n\r\nstep 1   done")
        assert result.suffix == ".md"
        assert "# Runbook" in result.text
        assert "\r" not in result.text
        assert "step 1 done" in result.text
        assert result.truncated is False

    def test_html_strips_tags_and_scripts(self):
        html = b"<html><script>alert(1)</script><h1>Title</h1><p>Body &amp; more</p></html>"
        result = extract_text("a.html", html)
        assert "alert(1)" not in result.text
        assert "Title" in result.text and "Body & more" in result.text

    def test_unsupported_suffix_is_rejected(self):
        with pytest.raises(UnsupportedFormat) as excinfo:
            extract_text("archive.zip", b"PK\x03\x04")
        assert excinfo.value.code == "unsupported_format"

    def test_binary_content_is_not_treated_as_text(self):
        with pytest.raises(UnsupportedFormat):
            extract_text("weird.txt", b"\x00\x01\x02binary")

    def test_empty_document_raises(self):
        with pytest.raises(EmptyDocument):
            extract_text("blank.md", b"   \n\n  ")

    def test_long_text_is_truncated_with_flag(self):
        result = extract_text("big.txt", b"x" * 50, max_chars=10)
        assert result.truncated is True
        assert len(result.text) == 10

    def test_missing_optional_extractor_reports_install_hint(self):
        error = _missing("pypdf", ".pdf")
        assert isinstance(error, ExtractionUnavailable)
        assert error.code == "extraction_unavailable"
        assert 'pip install -e ".[docs]"' in str(error)

    def test_normalize_keeps_paragraph_breaks(self):
        assert normalize_text("a\r\n\r\n\r\n\r\nb") == "a\n\nb"


class TestDocumentId:
    def test_chinese_filename_falls_back_to_random_id(self):
        value = default_document_id("运维手册 v2.pdf")
        assert value.startswith("doc-")
        assert len(value) == 12

    def test_ascii_filename_keeps_readable_stem(self):
        assert default_document_id("ops-runbook.v2.pdf") == "ops-runbook.v2"

    def test_unsafe_characters_are_replaced(self):
        assert default_document_id("a b?.md") == "a-b"

    def test_path_prefix_is_ignored(self):
        assert default_document_id("../ops/runbook.md") == "runbook"


class TestImportApi:
    def test_preview_reports_chunk_count(self, api):
        client, _, _ = api
        response = client.post("/knowledge/documents/preview", json={"text": "x" * 1200})
        assert response.status_code == 200
        body = response.json()
        assert body["chunk_count"] >= 3
        assert body["characters"] == 1200
        assert len(body["chunks"]) == 3

    def test_upload_then_import_writes_document(self, api):
        client, service, _ = api
        staged = _upload_one(client, "runbook.md", b"# Runbook\n\nrestart the gateway")
        assert staged["format"] == "md"
        assert staged["suggested_document_id"] == "runbook"
        assert staged["chunk_count"] >= 1

        created = client.post("/knowledge/imports", json={
            "staged_id": staged["staged_id"], "document_id": "runbook",
            "version": "v1", "department": "ops", "permission": "employee",
        })
        assert created.status_code == 202
        job = _wait(client, created.json()["job_id"])
        assert job["status"] == "succeeded"
        assert job["completed"] == 1
        assert job["items"][0]["chunk_count"] >= 1
        assert service.calls[0]["tenant_id"] == "t1"
        assert service.calls[0]["document_id"] == "runbook"

    def test_staged_document_cannot_be_imported_twice(self, api):
        client, _, _ = api
        staged_id = _upload_one(client, "a.md", b"hello world")["staged_id"]
        first = client.post("/knowledge/imports", json={"staged_id": staged_id})
        assert first.status_code == 202
        second = client.post("/knowledge/imports", json={"staged_id": staged_id})
        assert second.status_code == 410
        assert second.json()["detail"]["code"] == "staged_expired"

    def test_batch_upload_keeps_good_files_and_reports_bad_ones(self, api):
        client, _, _ = api
        response = _upload_many(client, [
            ("ops.md", b"# Ops\n\nrunbook body", "text/markdown"),
            ("dump.zip", b"PK\x03\x04binary", "application/zip"),
            ("blank.md", b"   ", "text/markdown"),
        ])
        assert response.status_code == 201
        body = response.json()
        assert body["accepted"] == 1
        assert body["rejected"] == 2
        ok, unsupported, empty = body["items"]
        assert ok["filename"] == "ops.md" and ok["staged_id"]
        assert unsupported["error_code"] == "unsupported_format"
        assert empty["error_code"] == "empty_document"

    def test_batch_upload_enforces_file_count(self, api):
        client, _, _ = api
        files = [(f"f{index}.md", b"body", "text/markdown") for index in range(21)]
        response = _upload_many(client, files)
        assert response.status_code == 413
        assert response.json()["detail"]["code"] == "too_many_files"

    def test_batch_import_runs_every_staged_document(self, api):
        client, service, _ = api
        batch = _upload_many(client, [
            ("one.md", b"first body", "text/markdown"),
            ("two.md", b"second body", "text/markdown"),
        ]).json()
        refs = [{"staged_id": item["staged_id"],
                 "document_id": item["suggested_document_id"]} for item in batch["items"]]
        created = client.post("/knowledge/imports", json={
            "documents": refs, "version": "v2", "department": "ops", "permission": "employee",
        })
        assert created.status_code == 202
        job = _wait(client, created.json()["job_id"])
        assert job["status"] == "succeeded"
        assert job["total"] == 2 and job["completed"] == 2
        assert {item["document_id"] for item in job["items"]} == {"one", "two"}
        assert len(service.calls) == 2
        assert all(call["version"] == "v2" for call in service.calls)

    def test_batch_import_rejects_duplicate_staged_ids(self, api):
        client, _, _ = api
        staged_id = _upload_one(client, "dup.md", b"body")["staged_id"]
        response = client.post("/knowledge/imports", json={
            "documents": [{"staged_id": staged_id}, {"staged_id": staged_id}],
        })
        assert response.status_code == 422
        assert response.json()["detail"]["code"] == "duplicate_staged_id"

    def test_batch_import_fails_when_one_staged_id_is_gone(self, api):
        client, _, _ = api
        staged_id = _upload_one(client, "a.md", b"body")["staged_id"]
        response = client.post("/knowledge/imports", json={
            "documents": [{"staged_id": staged_id}, {"staged_id": "deadbeefdeadbeef"}],
        })
        assert response.status_code == 410
        assert response.json()["detail"]["code"] == "staged_expired"
        # 整批不消费：合法的那一个还能重新提交
        retry = client.post("/knowledge/imports", json={"staged_id": staged_id})
        assert retry.status_code == 202

    def test_unsupported_format_is_reported_per_item(self, api):
        client, _, _ = api
        response = _upload(client, "dump.zip", b"PK\x03\x04binary", "application/zip")
        assert response.status_code == 201
        item = response.json()["items"][0]
        assert item["error_code"] == "unsupported_format"
        assert "staged_id" not in item

    def test_empty_upload_is_reported_per_item(self, api):
        client, _, _ = api
        response = _upload(client, "blank.md", b"   ")
        assert response.status_code == 201
        assert response.json()["items"][0]["error_code"] == "empty_document"

    def test_upload_honours_size_limit(self, api, monkeypatch):
        monkeypatch.setenv("AGENT_UPLOAD_MAX_BYTES", "16")
        client, _, _ = api
        response = _upload(client, "big.md", b"x" * 64)
        assert response.status_code == 201
        assert response.json()["items"][0]["error_code"] == "file_too_large"

    def test_import_requires_write_permission(self, api):
        client, service, app = api
        app.dependency_overrides[_signed_identity] = lambda: TrustedIdentity(
            app_id="app", tenant_id="t1", user_id="u2", role="employee")
        response = client.post("/knowledge/imports", json={
            "text": "secret policy", "document_id": "policy", "permission": "employee",
        })
        assert response.status_code == 403
        assert service.calls == []

    def test_import_requires_document_id_for_raw_text(self, api):
        client, _, _ = api
        response = client.post("/knowledge/imports", json={"text": "abc"})
        assert response.status_code == 422

    def test_job_is_not_visible_to_another_tenant(self, api):
        client, _, app = api
        created = client.post("/knowledge/imports", json={
            "text": "tenant one doc", "document_id": "d1",
        })
        job_id = created.json()["job_id"]
        app.dependency_overrides[_signed_identity] = lambda: TrustedIdentity(
            app_id="app", tenant_id="t2", user_id="u9", role="admin")
        response = client.get(f"/knowledge/imports/{job_id}")
        assert response.status_code == 404


class TestBodyLimit:
    """上传路由单独放宽上限，其余受保护路径仍按 1 MiB 预鉴权上限。"""

    def test_upload_path_gets_its_own_limit(self, monkeypatch):
        monkeypatch.setenv("AGENT_UPLOAD_MAX_BYTES", "5242880")
        monkeypatch.setenv("AGENT_INTERNAL_MAX_BODY_BYTES", "1048576")
        assert max_body_bytes_for("/knowledge/documents/upload") == 5 * 1024 * 1024
        assert max_body_bytes_for("/knowledge/documents/preview") == 1024 * 1024
        assert max_body_bytes_for("/chat") == 1024 * 1024

    def test_invalid_limit_falls_back_to_default(self, monkeypatch):
        monkeypatch.setenv("AGENT_UPLOAD_MAX_BYTES", "not-a-number")
        assert max_body_bytes_for("/knowledge/documents/upload") == 20 * 1024 * 1024


class TestImporterUnit:
    def test_partial_status_when_one_document_fails(self):
        class Flaky(FakeService):
            def add_document(self, **kwargs):
                if kwargs["document_id"] == "bad":
                    raise ValueError("invalid department")
                return super().add_document(**kwargs)

        service = Flaky()
        importer = KnowledgeImporter(lambda: service)
        job = importer.submit(tenant_id="t1", role="admin", documents=[
            ImportDocument(filename="a.md", text="ok", document_id="good"),
            ImportDocument(filename="b.md", text="ok", document_id="bad"),
        ])
        deadline = time.time() + 5
        while time.time() < deadline and importer.get("t1", job.job_id).status not in (
                "succeeded", "partial", "failed"):
            time.sleep(0.02)
        result = importer.get("t1", job.job_id)
        assert result.status == "partial"
        assert result.failed == 1
        failed = [item for item in result.items if item.status == "failed"][0]
        assert failed.error_code == "invalid_document"

    def test_unknown_job_returns_none(self):
        importer = KnowledgeImporter(lambda: FakeService())
        assert importer.get("t1", "missing") is None

    def test_documents_run_concurrently_up_to_the_worker_count(self):
        barrier = threading.Barrier(2, timeout=3)

        class Rendezvous(FakeService):
            def add_document(self, **kwargs):
                barrier.wait()
                return super().add_document(**kwargs)

        importer = KnowledgeImporter(lambda: Rendezvous(), max_workers=2)
        job = importer.submit(tenant_id="t1", role="admin", documents=[
            ImportDocument(filename="a.md", text="a", document_id="a"),
            ImportDocument(filename="b.md", text="b", document_id="b"),
        ])
        deadline = time.time() + 5
        while time.time() < deadline and importer.get("t1", job.job_id).status not in (
                "succeeded", "partial", "failed"):
            time.sleep(0.02)
        result = importer.get("t1", job.job_id)
        assert result.status == "succeeded", [item.error for item in result.items]
        assert result.completed == 2

    def test_worker_count_is_bounded_by_file_limit(self):
        assert KnowledgeImporter(lambda: FakeService(), max_workers=1).max_workers == 1
        assert KnowledgeImporter(lambda: FakeService(), max_workers=99).max_workers == 20

    def test_worker_count_reads_the_environment(self, monkeypatch):
        monkeypatch.setenv("AGENT_IMPORT_WORKERS", "3")
        assert KnowledgeImporter(lambda: FakeService()).max_workers == 3

    def test_submit_rejects_empty_document_list(self):
        importer = KnowledgeImporter(lambda: FakeService())
        with pytest.raises(ValueError):
            importer.submit(tenant_id="t1", role="admin", documents=[])
