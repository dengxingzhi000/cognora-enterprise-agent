"""Signed, tenant-scoped knowledge document management API."""
from __future__ import annotations

import os
import time
from collections.abc import Callable
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from pydantic import AliasChoices, BaseModel, Field, field_validator, model_validator

from knowledge.extract import (
    DEFAULT_MAX_CHARS,
    ExtractionError,
    extract_text,
)
from knowledge.imports import ImportDocument, KnowledgeImporter, default_document_id
from knowledge.pgvector_store import PgVectorUnavailable
from knowledge.service import can_manage
from security.internal_auth import TrustedIdentity, trusted_identity

_KEY_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$"
_DEPARTMENT_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$"
_UPLOAD_MAX_BYTES_DEFAULT = 20 * 1024 * 1024
_UPLOAD_CHUNK_BYTES = 1 * 1024 * 1024
_MAX_UPLOAD_FILES = 20


def upload_max_bytes() -> int:
    """单次上传上限；只为上传路由放宽，其余受保护路径仍是 1 MiB。"""
    raw = os.getenv("AGENT_UPLOAD_MAX_BYTES", "")
    try:
        value = int(raw) if raw else _UPLOAD_MAX_BYTES_DEFAULT
    except ValueError:
        value = _UPLOAD_MAX_BYTES_DEFAULT
    return value if value > 0 else _UPLOAD_MAX_BYTES_DEFAULT


async def _read_upload(upload: UploadFile, limit: int) -> bytes:
    """分块读，超限立即 413，避免把超大文件整个读进内存。"""
    pieces: list[bytes] = []
    size = 0
    while True:
        chunk = await upload.read(_UPLOAD_CHUNK_BYTES)
        if not chunk:
            break
        size += len(chunk)
        if size > limit:
            raise HTTPException(
                status_code=413,
                detail={"code": "file_too_large", "message": f"upload exceeds {limit} bytes"},
            )
        pieces.append(chunk)
    return b"".join(pieces)



class KnowledgeDocumentRequest(BaseModel):
    document_id: str = Field(validation_alias=AliasChoices("document_id", "documentId"),
                             pattern=_KEY_PATTERN)
    version: str = Field(pattern=_KEY_PATTERN)
    department: str = Field(pattern=_DEPARTMENT_PATTERN)
    permission: Literal["employee", "finance", "manager", "admin"]
    text: str = Field(min_length=1, max_length=100_000)

    @field_validator("text")
    @classmethod
    def text_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("text must not be blank")
        return value


class KnowledgePreviewRequest(BaseModel):
    text: str = Field(min_length=1, max_length=DEFAULT_MAX_CHARS)
    limit: int = Field(default=3, ge=1, le=10)


class ImportSourceRef(BaseModel):
    """批量导入里的单个来源：上传后拿到的 staged_id，可选覆盖 document_id。"""

    staged_id: str = Field(pattern=r"^[A-Za-z0-9]{8,64}$")
    document_id: str | None = Field(default=None, pattern=_KEY_PATTERN)


class KnowledgeImportRequest(BaseModel):
    """导入来源三选一：单个 ``staged_id``、批量 ``documents``、或直接 ``text``。"""

    staged_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9]{8,64}$")
    documents: list[ImportSourceRef] | None = Field(default=None, min_length=1, max_length=20)
    text: str | None = Field(default=None, max_length=DEFAULT_MAX_CHARS)
    document_id: str | None = Field(default=None, pattern=_KEY_PATTERN)
    version: str = Field(default="v1", pattern=_KEY_PATTERN)
    department: str = Field(default="general", pattern=_DEPARTMENT_PATTERN)
    permission: Literal["employee", "finance", "manager", "admin"] = "employee"

    @model_validator(mode="after")
    def require_single_source(self):
        has_text = bool(self.text and self.text.strip())
        has_batch = bool(self.documents)
        sources = int(bool(self.staged_id)) + int(has_batch) + int(has_text)
        if sources != 1:
            raise ValueError("provide exactly one of staged_id, documents or text")
        if has_batch and self.document_id:
            raise ValueError("per-document document_id must be set inside documents[]")
        if has_text and not self.document_id:
            raise ValueError("document_id is required when importing raw text")
        return self


def _signed_identity(request: Request) -> TrustedIdentity:
    """Require the identity verified by the internal-signature middleware."""
    identity = trusted_identity(request)
    if identity is None:
        raise HTTPException(status_code=401, detail="trusted identity required")
    return identity


def _service(service_getter):
    try:
        return service_getter()
    except PgVectorUnavailable as exc:
        raise HTTPException(status_code=503, detail="knowledge backend unavailable") from exc


def create_knowledge_router(service_getter: Callable) -> APIRouter:
    router = APIRouter(prefix="/knowledge", tags=["knowledge"])
    importer = KnowledgeImporter(service_getter)

    @router.get("/documents")
    def list_documents(
        identity: Annotated[TrustedIdentity, Depends(_signed_identity)],
        limit: int = Query(default=20, ge=1, le=100),
        offset: int = Query(default=0, ge=0),
    ):
        service = _service(service_getter)
        try:
            documents = service.list_documents(identity.tenant_id, identity.role)
        except PgVectorUnavailable as exc:
            raise HTTPException(status_code=503, detail="knowledge backend unavailable") from exc
        return {"documents": documents[offset:offset + limit], "total": len(documents),
                "limit": limit, "offset": offset}

    @router.post("/documents", status_code=201)
    def ingest_document(
        payload: KnowledgeDocumentRequest,
        identity: Annotated[TrustedIdentity, Depends(_signed_identity)],
    ):
        service = _service(service_getter)
        try:
            return service.add_document(
                **payload.model_dump(), tenant_id=identity.tenant_id, role=identity.role,
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except PgVectorUnavailable as exc:
            raise HTTPException(status_code=503, detail="knowledge backend unavailable") from exc

    @router.get("/documents/{document_id}/{version}")
    def get_document(
        document_id: str,
        version: str,
        identity: Annotated[TrustedIdentity, Depends(_signed_identity)],
    ):
        service = _service(service_getter)
        try:
            return service.get_document(
                document_id, version, identity.tenant_id, identity.role,
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except PgVectorUnavailable as exc:
            raise HTTPException(status_code=503, detail="knowledge backend unavailable") from exc

    @router.delete("/documents/{document_id}/{version}")
    def delete_document(
        document_id: str,
        version: str,
        identity: Annotated[TrustedIdentity, Depends(_signed_identity)],
    ):
        service = _service(service_getter)
        try:
            deleted = service.delete_document(
                document_id, version, identity.tenant_id, identity.role,
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except PgVectorUnavailable as exc:
            raise HTTPException(status_code=503, detail="knowledge backend unavailable") from exc
        return {"deleted": deleted}

    @router.get("/search")
    def search_knowledge(
        identity: Annotated[TrustedIdentity, Depends(_signed_identity)],
        query: str = Query(min_length=1),
        top_k: int = Query(default=3, ge=1, le=20),
    ):
        service = _service(service_getter)
        try:
            hits = service.search(query, identity.tenant_id, identity.role, top_k=top_k)
        except PgVectorUnavailable as exc:
            raise HTTPException(status_code=503, detail="knowledge backend unavailable") from exc
        return {"results": [{
            "text": hit.text,
            "tenant_id": hit.tenant_id,
            "department": hit.department,
            "document_id": hit.document_id,
            "version": hit.version,
            "permission": hit.permission,
            "chunk_id": hit.chunk_id,
        } for hit in hits]}

    @router.post("/documents/preview")
    def preview_document(
        payload: KnowledgePreviewRequest,
        identity: Annotated[TrustedIdentity, Depends(_signed_identity)],
    ):
        """只回答「会切成几段、前几段长什么样」，不写库、不向量化。"""
        return importer.preview(payload.text, limit=payload.limit)

    @router.post("/documents/upload", status_code=201)
    async def upload_document(
        identity: Annotated[TrustedIdentity, Depends(_signed_identity)],
        files: Annotated[list[UploadFile], File()],
    ):
        """一次上传 1..N 个文件：逐个抽取、暂存并回预览；单个文件失败不拖垮整批。"""
        if len(files) > _MAX_UPLOAD_FILES:
            raise HTTPException(
                status_code=413,
                detail={"code": "too_many_files",
                         "message": f"at most {_MAX_UPLOAD_FILES} files per upload"},
            )
        limit = upload_max_bytes()
        items: list[dict] = []
        accepted = 0
        for upload in files:
            filename = (upload.filename or "").strip() or "upload.bin"
            try:
                data = await _read_upload(upload, limit)
                extracted = extract_text(filename, data)
            except HTTPException as exc:
                detail: dict[str, object] = exc.detail if isinstance(exc.detail, dict) else {}
                items.append({
                    "filename": filename,
                    "error_code": detail.get("code", "upload_failed"),
                    "message": detail.get("message", "upload failed"),
                })
                continue
            except ExtractionError as exc:
                items.append({
                    "filename": filename,
                    "error_code": exc.code,
                    "message": str(exc)[:200],
                })
                continue

            staged = importer.stage(
                tenant_id=identity.tenant_id, role=identity.role, filename=filename,
                text=extracted.text, characters=extracted.characters,
                truncated=extracted.truncated,
            )
            preview = importer.preview(extracted.text)
            accepted += 1
            items.append({
                "staged_id": staged.staged_id,
                "filename": filename,
                "format": extracted.suffix.lstrip("."),
                "characters": extracted.characters,
                "truncated": extracted.truncated,
                "meta": extracted.meta,
                "suggested_document_id": default_document_id(filename),
                "chunk_count": preview["chunk_count"],
                "chunks": preview["chunks"],
                "expires_in": max(0, int(staged.expires_at - time.time())),
            })
        return {"items": items, "accepted": accepted, "rejected": len(items) - accepted}

    @router.post("/imports", status_code=202)
    def create_import(
        payload: KnowledgeImportRequest,
        identity: Annotated[TrustedIdentity, Depends(_signed_identity)],
    ):
        if not can_manage(identity.role, payload.permission):
            raise HTTPException(
                status_code=403,
                detail={"code": "forbidden", "message": "role cannot import this permission"},
            )
        documents: list[ImportDocument] = []
        if payload.documents:
            refs = [ref.staged_id for ref in payload.documents]
            try:
                staged_items = importer.staging.take_many(identity.tenant_id, refs)
            except ValueError as exc:
                raise HTTPException(
                    status_code=422,
                    detail={"code": "duplicate_staged_id", "message": str(exc)},
                ) from exc
            if staged_items is None:
                raise HTTPException(
                    status_code=410,
                    detail={"code": "staged_expired",
                             "message": "an upload expired, was already imported or belongs to another tenant"},
                )
            for ref, staged in zip(payload.documents, staged_items, strict=True):
                documents.append(ImportDocument(
                    filename=staged.filename, text=staged.text,
                    document_id=ref.document_id or default_document_id(staged.filename),
                    version=payload.version, department=payload.department,
                    permission=payload.permission,
                ))
        elif payload.staged_id:
            single = importer.staging.take(identity.tenant_id, payload.staged_id)
            if single is None:
                raise HTTPException(
                    status_code=410,
                    detail={"code": "staged_expired", "message": "upload expired or already imported"},
                )
            documents.append(ImportDocument(
                filename=single.filename, text=single.text,
                document_id=payload.document_id or default_document_id(single.filename),
                version=payload.version, department=payload.department,
                permission=payload.permission,
            ))
        else:
            text = (payload.text or "").strip()
            if not text:
                raise HTTPException(
                    status_code=422,
                    detail={"code": "empty_document", "message": "document has no text"},
                )
            documents.append(ImportDocument(
                filename=f"{payload.document_id}.txt", text=text,
                document_id=payload.document_id or "",
                version=payload.version, department=payload.department,
                permission=payload.permission,
            ))
        job = importer.submit(tenant_id=identity.tenant_id, role=identity.role,
                              documents=documents)
        return job.to_dict(importer.durable)

    @router.get("/imports/{job_id}")
    def get_import(
        job_id: str,
        identity: Annotated[TrustedIdentity, Depends(_signed_identity)],
    ):
        job = importer.get(identity.tenant_id, job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="import job not found")
        return job.to_dict(importer.durable)

    return router
