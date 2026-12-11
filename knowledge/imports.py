"""知识库导入：暂存 → 预览 → 异步入库。

链路与设计取舍：

* 上传先在 :class:`StagingStore` 暂存正文（一次性消费），前端确认分片预览后再
  提交导入，避免"导错了整版覆盖"——``document_id + version`` 是唯一键，覆盖是
  破坏性操作。
* 执行在一个小线程池里并发（默认 2 个工作线程，``AGENT_IMPORT_WORKERS`` 可调）：
  ``KnowledgeService.add_document`` 内部要算 embedding 再写 pgvector，线程太多只会把
  CPU 和连接池一起打满，所以默认远低于文件数上限。
* 单个文件失败不影响其余文件，job 终态为 ``partial``；错误只回错误码和固定文案，
  不回显堆栈。
* 与仓库其他任务一致：没有 Postgres 时 job 状态在进程内存里，``durable=False``
  会随响应返回。已写入知识库的文档不受影响，重启只需重导未完成的 job。
"""
from __future__ import annotations

import os
import re
import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Protocol

from .document import Document
from .ingestion import ingest


class KnowledgeWriter(Protocol):
    """导入只依赖写入能力，方便测试替换成假实现。"""

    def add_document(self, *, document_id: str, version: str, department: str,
                     permission: str, text: str, tenant_id: str, role: str) -> dict: ...

_SAFE_KEY_RE = re.compile(r"[^A-Za-z0-9._-]+")
_VERSION_ONLY_RE = re.compile(r"v?\d+(?:[._-]\d+)*")
_KEY_MAX = 64
_MAX_FILES = 20
_JOB_TTL_SECONDS = 24 * 3600
_JOB_LIMIT = 200
_STAGING_TTL_SECONDS = 1800
_STAGING_LIMIT = 200

DEFAULT_IMPORT_WORKERS = 2

JOB_QUEUED = "queued"
JOB_RUNNING = "running"
JOB_SUCCEEDED = "succeeded"
JOB_PARTIAL = "partial"
JOB_FAILED = "failed"

ITEM_PENDING = "pending"
ITEM_SUCCEEDED = "succeeded"
ITEM_FAILED = "failed"

TERMINAL_STATUSES = frozenset({JOB_SUCCEEDED, JOB_PARTIAL, JOB_FAILED})


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name, "")
    try:
        value = int(raw) if raw else default
    except ValueError:
        value = default
    return value if value > 0 else default


def default_document_id(filename: str) -> str:
    """从文件名派生 document_id：只保留 ``[A-Za-z0-9._-]``。

    纯中文名清洗后常常只剩 ``v2`` 这类残片（版本号、序号），当语义全丢时回落到
    随机 ID——``document_id`` 是覆盖写入的唯一键，撞名比不好看危险得多。
    """
    stem = (filename or "").rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    if "." in stem:
        stem = stem.rsplit(".", 1)[0]
    cleaned = _SAFE_KEY_RE.sub("-", stem).strip("-._")[:_KEY_MAX]
    if len(cleaned) < 3 or _VERSION_ONLY_RE.fullmatch(cleaned):
        return f"doc-{uuid.uuid4().hex[:8]}"
    return cleaned


@dataclass
class ImportDocument:
    """一次导入里的单个文档（正文已在内存里，不再回读文件）。"""

    filename: str
    text: str
    document_id: str
    version: str = "v1"
    department: str = "general"
    permission: str = "employee"


@dataclass
class StagedDocument:
    staged_id: str
    tenant_id: str
    role: str
    filename: str
    text: str
    characters: int
    truncated: bool
    created_at: float = field(default_factory=time.time)
    expires_at: float = 0.0


class StagingStore:
    """一次性暂存：``take`` 之后无法再次导入，防止重复提交。"""

    durable = False

    def __init__(self, ttl_seconds: int = _STAGING_TTL_SECONDS, limit: int = _STAGING_LIMIT):
        self._items: dict[str, StagedDocument] = {}
        self._lock = threading.Lock()
        self._ttl = ttl_seconds
        self._limit = limit

    def put(self, *, tenant_id: str, role: str, filename: str, text: str,
            characters: int, truncated: bool) -> StagedDocument:
        staged = StagedDocument(
            staged_id=uuid.uuid4().hex, tenant_id=tenant_id, role=role, filename=filename,
            text=text, characters=characters, truncated=truncated,
            expires_at=time.time() + self._ttl,
        )
        with self._lock:
            self._evict_locked()
            self._items[staged.staged_id] = staged
        return staged

    def take(self, tenant_id: str, staged_id: str) -> StagedDocument | None:
        with self._lock:
            staged = self._items.get(staged_id)
            if staged is None or staged.tenant_id != tenant_id:
                return None
            if staged.expires_at <= time.time():
                self._items.pop(staged_id, None)
                return None
            return self._items.pop(staged_id, None)

    def take_many(self, tenant_id: str, staged_ids: list[str]) -> list[StagedDocument] | None:
        """批量消费：任一 id 缺失/过期/跨租户则整体不消费，避免部分提交。"""
        if not staged_ids:
            return []
        if len(set(staged_ids)) != len(staged_ids):
            raise ValueError("duplicate staged_id in import request")
        now = time.time()
        with self._lock:
            staged = []
            for staged_id in staged_ids:
                item = self._items.get(staged_id)
                if item is None or item.tenant_id != tenant_id or item.expires_at <= now:
                    return None
                staged.append(item)
            for staged_id in staged_ids:
                self._items.pop(staged_id, None)
            return staged

    def _evict_locked(self) -> None:
        now = time.time()
        for key in [k for k, v in self._items.items() if v.expires_at <= now]:
            self._items.pop(key, None)
        while len(self._items) >= self._limit:
            oldest = min(self._items, key=lambda k: self._items[k].created_at)
            self._items.pop(oldest, None)


@dataclass
class ImportItem:
    filename: str
    document_id: str
    version: str
    department: str
    permission: str
    status: str = ITEM_PENDING
    chunk_count: int = 0
    characters: int = 0
    error_code: str | None = None
    error: str | None = None

    def to_dict(self) -> dict:
        return {
            "filename": self.filename,
            "document_id": self.document_id,
            "version": self.version,
            "department": self.department,
            "permission": self.permission,
            "status": self.status,
            "chunk_count": self.chunk_count,
            "characters": self.characters,
            "error_code": self.error_code,
            "error": self.error,
        }


@dataclass
class ImportJob:
    job_id: str
    tenant_id: str
    role: str
    items: list[ImportItem]
    status: str = JOB_QUEUED
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)

    @property
    def total(self) -> int:
        return len(self.items)

    @property
    def completed(self) -> int:
        return sum(1 for item in self.items if item.status != ITEM_PENDING)

    @property
    def failed(self) -> int:
        return sum(1 for item in self.items if item.status == ITEM_FAILED)

    def to_dict(self, durable: bool) -> dict:
        return {
            "job_id": self.job_id,
            "status": self.status,
            "total": self.total,
            "completed": self.completed,
            "failed": self.failed,
            "durable": durable,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "items": [item.to_dict() for item in self.items],
        }


class KnowledgeImporter:
    """导入调度器：提交即返回 job，文档在固定大小的线程池里并发执行。

    并发度由 ``AGENT_IMPORT_WORKERS``（默认 2）控制并夹在 ``[1, 20]``：
    ``add_document`` 里是本地 embedding 计算加一次写库，超过 4 个线程基本只有
    上下文切换的收益，再高反而抢 CPU。
    """

    durable = False

    def __init__(self, service_getter: Callable[[], KnowledgeWriter],
                 staging: StagingStore | None = None,
                 max_workers: int | None = None,
                 job_ttl_seconds: int = _JOB_TTL_SECONDS,
                 job_limit: int = _JOB_LIMIT):
        self._service_getter = service_getter
        self.staging = staging or StagingStore()
        requested = max_workers or _env_int("AGENT_IMPORT_WORKERS", DEFAULT_IMPORT_WORKERS)
        self.max_workers = max(1, min(requested, _MAX_FILES))
        self._executor = ThreadPoolExecutor(
            max_workers=self.max_workers, thread_name_prefix="knowledge-import")
        self._jobs: dict[str, ImportJob] = {}
        self._lock = threading.Lock()
        self._ttl = job_ttl_seconds
        self._limit = job_limit

    # ---- 暂存与预览 -------------------------------------------------

    def stage(self, *, tenant_id: str, role: str, filename: str, text: str,
              characters: int, truncated: bool) -> StagedDocument:
        return self.staging.put(
            tenant_id=tenant_id, role=role, filename=filename,
            text=text, characters=characters, truncated=truncated,
        )

    def preview(self, text: str, *, limit: int = 3) -> dict:
        """不落库、不向量化，只回答「会被切成几段、前几段长什么样」。"""
        chunks = ingest(Document(text=text))
        return {
            "chunk_count": len(chunks),
            "characters": len(text),
            "chunks": [
                {"chunk_id": chunk.chunk_id, "characters": len(chunk.text),
                 "text": chunk.text[:400]}
                for chunk in chunks[:max(1, limit)]
            ],
        }

    # ---- 导入 -------------------------------------------------------

    def submit(self, *, tenant_id: str, role: str, documents: list[ImportDocument]) -> ImportJob:
        if not documents:
            raise ValueError("at least one document is required")
        if len(documents) > _MAX_FILES:
            raise ValueError(f"at most {_MAX_FILES} documents per import")
        items = [
            ImportItem(filename=doc.filename, document_id=doc.document_id,
                       version=doc.version, department=doc.department,
                       permission=doc.permission, characters=len(doc.text))
            for doc in documents
        ]
        job = ImportJob(job_id=uuid.uuid4().hex, tenant_id=tenant_id, role=role, items=items)
        with self._lock:
            self._evict_locked()
            self._jobs[job.job_id] = job
        for document, item in zip(documents, items, strict=True):
            self._executor.submit(self._run_item, job.job_id, tenant_id, role, document, item)
        return job

    def get(self, tenant_id: str, job_id: str) -> ImportJob | None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None or job.tenant_id != tenant_id:
                return None
            return job

    def _run_item(self, job_id: str, tenant_id: str, role: str,
                  document: ImportDocument, item: ImportItem) -> None:
        """单个文档一个任务；不改其他 item，终态由最后一个完成者结算。"""
        error_code: str | None = None
        error: str | None = None
        chunk_count = 0
        try:
            service = self._service_getter()
            result = service.add_document(
                document_id=document.document_id,
                version=document.version,
                department=document.department,
                permission=document.permission,
                text=document.text,
                tenant_id=tenant_id,
                role=role,
            )
            chunk_count = int(result.get("chunk_count", 0))
        except PermissionError as exc:
            error_code = "forbidden"
            error = (str(exc) or "role cannot write this permission")[:200]
        except ValueError as exc:
            error_code = "invalid_document"
            error = str(exc)[:200]
        except Exception as exc:  # noqa: BLE001 - 单文件失败不阻断其余文件
            error_code = "backend_unavailable"
            error = f"knowledge backend failed ({type(exc).__name__})"

        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return
            if job.status == JOB_QUEUED:
                job.status = JOB_RUNNING
            item.status = ITEM_FAILED if error_code else ITEM_SUCCEEDED
            item.chunk_count = chunk_count
            item.error_code = error_code
            item.error = error
            job.updated_at = time.time()
            if job.completed == job.total:
                failed = job.failed
                if failed == job.total:
                    job.status = JOB_FAILED
                elif failed:
                    job.status = JOB_PARTIAL
                else:
                    job.status = JOB_SUCCEEDED

    def _evict_locked(self) -> None:
        now = time.time()
        for key in [k for k, v in self._jobs.items()
                    if v.status in TERMINAL_STATUSES and now - v.updated_at > self._ttl]:
            self._jobs.pop(key, None)
        while len(self._jobs) >= self._limit:
            terminal = [k for k, v in self._jobs.items() if v.status in TERMINAL_STATUSES]
            victim = (min(terminal, key=lambda k: self._jobs[k].updated_at)
                      if terminal else min(self._jobs, key=lambda k: self._jobs[k].created_at))
            self._jobs.pop(victim, None)
