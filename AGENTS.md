# AGENTS.md — Enterprise Agent

Compact guidance for future OpenCode sessions. Only repo-specific, hard-to-infer facts.

## What this repo is
- Self-built Enterprise AI Operations Agent (Python 3.12 / 3.13, FastAPI, DeepSeek via OpenAI-compatible API).
- Architecture: `FastAPI Gateway (:8762) → LangGraph StateGraph Runtime (plan/execute nodes) → Tool Registry → MCP/DB/RAG → Policy/HITL → Workflow → Eval/Obs`.
- Strategy: FastAPI + Pydantic are the production API boundary and LangGraph is the required core agent framework. Do not add a second agent framework without replacing a proven capability.
- Three target scenarios (in order): IT Ops → Contract Compliance → Sales Analytics. Operates against the sibling `cognora-aura-platform` repo.

## Setup & run (Windows, PowerShell)
```powershell
cd D:\ProgramProject\cognora-aura-platform\enterprise-agent
py -m venv .venv
.\.venv\Scripts\activate
pip install -e .         # LangGraph/LangChain Core/Tenacity/Prometheus required; extras: .[mcp] .[observability] .[langgraph]
copy .env.example .env   # fill DEEPSEEK_API_KEY (real or sk-xxxx for echo fallback)
pytest -q                # 498 passed, 31 skipped on Python 3.13
uvicorn apps.api.main:app --port 8762 --reload
# DeepSeek connectivity sanity check:
python scripts/check_deepseek.py
```
- `.env` is git-ignored; never commit `DEEPSEEK_API_KEY` or any real key (PR template explicitly checks this).
- Without a real key the runtime degrades to echo (`[runtime-echo] <task>`) — see `agent/runtime/llm_planner.py:14` — so tests still pass offline.
- Verification boundary: the offline install measured **498 passed / 31 skipped**
  on Python 3.13, including the assistance module. CI also provisions Postgres
  and runs persistence/concurrency/kill-restart cases.

## TDD discipline (REQUIRED)
This repo is built RED → GREEN per stage. Before any implementation:
1. Write a failing test in `tests/test_<stage>.py` (file naming reflects stage: `test_health`, `test_runtime_loop`, `test_planner_llm`, `test_tools`, `test_knowledge`, `test_memory`, `test_policy`, `test_workflow`, `test_eval_obs`, `test_stage8`).
2. Run `pytest -q` to confirm RED.
3. Implement the minimum to go GREEN; refactor only after green.
- PR template enforces: `pytest -q` green + RED-first tests + no secrets.
- `pytest-asyncio` is `asyncio_mode = "auto"` — plain `def test_` works for async too.

## Package layout (single installable, top-level packages)
- `apps/api/main.py` — FastAPI gateway; sync/async chat, task status/SSE, session history, approval/resume, knowledge/workflow APIs, `/ready`.
- `apps/api/async_tasks.py` + `task_router.py` — bounded worker queue, durable task status and tenant-scoped SSE.
- `agent/runtime/` — `loop.py` (compiled LangGraph `StateGraph` with plan/execute nodes and conditional routes, max 8), `state.py` (AgentState), `planner.py` (defaults), `llm_planner.py` (DeepSeek + JSON parser), `paused_tasks.py` (InMemory/Postgres paused state).
- `agent/tools/` — `registry.py` (LangChain Core `StructuredTool` catalog with Pydantic args schemas), `executor.py` (policy/HITL guard), `builtin.py` (typed ops tools), `analysis.py` (read-only system/workflow/trace tools).
- `agent/mcp/server.py` — optional MCP server for metrics/logs/git (requires `.[mcp]`).
- `agent/memory/` — `store.py` (five layers), `episodic.py` (task transitions + similarity recall), `conversation.py` (tenant/user/session history).
- `knowledge/` — document/ingestion/store/embedding/vector_index/pgvector_store/seed plus `service.py` role ACL and document management. pgvector is strict when enabled; semantic OpenAI-compatible embeddings, paragraph chunking, HNSW and Cohere rerank are optional.
- `security/` — `policy.py` (PolicyEngine) and `approval.py` (ApprovalStore + InMemory/Postgres repositories).
- `workflow/` — native LangGraph expense graph + `service.py` tenant/approval-bound execute/resume, read-only scenario `registry.py`, checkpoints, nodes and fixtures.
- `observability/` — process-shared Tracer, optional Postgres trace store, W3C traceparent propagation, official Prometheus registry, optional native OTel spans.
- `evaluation/evaluator.py` — expense, RAG recall/ACL and analysis-finding gates.
- `scripts/db/agent_schema.sql` — `agent_approval` / `agent_paused_task` DDL for `db_agent`.

## Cross-cutting invariants (do not break)
- **Planner JSON contract** (`agent/runtime/llm_planner.py:6`): LLM must only emit `{"action":"finish",...}` or `{"action":"call_tool","tool":...,"args":...}`. Anything else → fallback to `finish` with raw text. This is also the prompt-injection defense per `SECURITY.md`.
- **Tenant/permission filtering** in `knowledge/store.py` and `security/policy.py` must never be bypassable. Chunks always carry `tenant_id / department / permission / version`.
- **Policy check before tool execution** — LLM never calls tools directly; `guarded_executor` + `PolicyEngine` are the enforcement points.
- **HITL approvals are single-use and exact-match.** `approved_approval_id` only opens the gate when the stored approval is `approved`/`in_progress`, unconsumed, and its `tool` + `args` equal the pending action. `/chat/{task_id}/resume` executes that one action deterministically. Persistence is repository-based: InMemory by default, Postgres when `AGENT_PG_DSN` is set; do not add process-local dicts outside the repository.
- **Tool observations carry a structured `outcome`** (`success`, `error`, `unknown_tool`, `denied`, `approval_required`). Runtime and resume must branch on it, never on message prefixes. Registry existence is checked before execution when supported; a `KeyError` raised by a known tool is `error` (ambiguous), never `unknown_tool`.
- **Every tool execution is timeout-bounded**, including the first `/chat` call. `execute_with_timeout` preserves `ContextVar` values in its worker; timeout leaves `failed/tool_timeout` and cannot kill the abandoned thread.
- **Uncertain write effects never auto-retry.** `failed(maybe_side_effect=true)` and reclaimed stale `started` rows return `manual reconciliation required`; only a confirmed side-effect-free failure may use the single retry. Clean failures release the approval back to `approved`; `scripts/ops/stuck_tool_effects.py` lists both stale and reconciliation-required rows.
- **LangGraph is required by every orchestration path.** `agent/runtime/loop.py` compiles real `plan`/`execute` nodes; `workflow/graph.py` compiles the single expense graph with native `interrupt`. There is no simulation adapter. `loop.run` remains the synchronous public entrypoint. Only Postgres checkpointing is optional: `PostgresSaver` needs `.[langgraph]` plus `AGENT_PG_DSN`; otherwise native `MemorySaver` is used. With `AGENT_STRICT_PERSISTENCE=true`, an unavailable configured Postgres saver fails closed.
- **Tools are framework-native.** `Tool` wraps LangChain Core `StructuredTool`; production tools declare Pydantic args schemas, and planner/MCP schemas are derived from those tools rather than maintained separately. `guarded_executor` remains the mandatory Policy/HITL enforcement point and binds the authenticated tenant into tool args before policy/schema processing.
- **Retries and metrics are framework-backed.** Workflow nodes use Tenacity and never retry `ToolTimeout`; `/metrics` uses the required official Prometheus client with standard collectors. Expense-workflow resume reclaims expired claims, validates the exact checkpoint expense and approved status, then claims and consumes the approval before `Command(resume=...)`. Default token counting is heuristic; `AGENT_TOKEN_COUNTER=tiktoken` is explicit opt-in. Do not restore decorative approvals, custom retry loops, loop detectors, metric text renderers, or memory metric backends.
- **Internal calls use HMAC-SHA256-V3.** Java and Python sign the same 13 fields, including platform-token hash, device id and idempotency key. New protected routes must be added to `is_protected_path`; standalone mode is the only unsigned path.
- **Async work is tenant/user scoped and recoverable.** `/chat/async` persists an immutable executable chat payload in Postgres, dispatches queued rows with `FOR UPDATE SKIP LOCKED`, renews owner leases, and fences terminal updates by owner. Restart recovers queued work without persisting bearer tokens; recovered SCM calls fail closed if delegated credentials are unavailable. The local queue is bounded and status/history/SSE never cross tenant/user boundaries.
- **Quota is fail-closed at the request boundary.** Tenant request rate and daily token budget are enforced before provider calls. Chat reserves context plus the bounded maximum planner output; production quotas use the atomic Postgres counter.
- **No fabricated operational data.** metrics/logs/git/db fixtures require explicit `AGENT_ENABLE_MOCK_TOOLS=1`; otherwise they raise `UNSUPPORTED_TOOL`. Production scenarios mark unavailable sources in their trace.
- **Analysis is read-only and tenant-scoped.** `system.*`, `workflow.*`, and `trace.explain` tools may inspect metadata and evidence but must never execute workflows or mutate state. Workflow topology/configuration comes from compiled graphs and workflow constants, not filtered static node lists; trace reads require an exact `tenant_id` match. Traces are process-shared across request Tracer instances, optionally persisted to Postgres for cross-replica reads, retention-bounded, redacted, size-bounded, and returned as copies.
- **Optional integrations degrade.** `mcp`, `opentelemetry-*`, `redis`, and `tiktoken` are optional groups; missing ones must skip or return an explicit `None`/503 where applicable, never fail the suite. LangGraph, LangChain Core, Tenacity, and Prometheus client are required.

## Stage roadmap (see `docs/superpowers/plans/2026-09-15-enterprise-agent-roadmap.md`)
All eight stages are implemented under TDD; optional pieces stay optional.
- Stage 2 MCP: stub is real (`agent/mcp`), server needs `.[mcp]`.
- Stage 3 RAG: local hashing embedding + vector index/rerank are always on; pgvector is opt-in locally and mandatory with `AGENT_STRICT_PERSISTENCE=true`. Knowledge seeds require an explicit tenant and never overwrite existing documents.
- Stage 4 Memory: Episodic is implemented (transitions + similarity recall), PG-backed only with a DSN.
- Stage 5 HITL: approvals/paused tasks have InMemory + Postgres repositories.
- Stage 7 Obs: memory Tracer and official Prometheus are always on; OTel spans need `.[observability]` plus an exporter endpoint.
- Stage 8: the core runtime now uses LangGraph; the expense workflow keeps parity tests plus optional PG checkpoints. Contract/sales scenarios are fixture-driven.
- Remote Postgres lives at `192.168.0.121:5432`; credentials come from the environment (`PGUSER`/`PGPASSWORD` or an injected `AGENT_PG_DSN`), never from repo files. Agent-owned tables use the dedicated `db_agent` database, initialised with `scripts/db/agent_schema.sql`; never point agent tables at a business `db_*` database.
- `AGENT_PG_DSN` is the **only** switch for approvals, paused tasks, episodic memory and checkpoints. `PG_DSN`/`POSTGRES_DSN` stay legacy MemoryStore settings. No DSN ⇒ InMemory/no external DB.
- Integration tests are opt-in: `AGENT_TEST_PG_DSN=postgresql://<user>:<password>@192.168.0.121:5432/db_agent pytest -q`. Without it, the PG/pgvector tests skip and the offline suite stays green.
- Historical spec/plan sources: `docs/superpowers/specs/2026-09-15-enterprise-agent-design.md` and matching `plans/`. They predate the LangGraph migration; trust current code, this file, and README for the implemented architecture.

## Things easy to miss
- `.idea/` is local PyCharm state (partially git-ignored via `.idea/.gitignore`); ignore it.
- `enterprise_agent.egg-info/`, `.pytest_cache/`, `.venv/`, `__pycache__/` are all in `.gitignore`.
- `.superpowers/` is git-ignored (do not commit superpowers skill cache).
- CI runs on Python 3.12 and 3.13 via `.github/workflows/ci.yml`: `pip install -e .`, a one-shot Postgres service, schema initialization, then `pytest -q -rs`; separate drill steps require the concurrency/kill-restart tests not to skip. No lint/typecheck steps are configured yet.
- `tests/test_health.py::test_chat_echo` and `tests/test_planner_llm.py::test_chat_goes_through_runtime` depend on echo-fallback when no key; they are not integration tests against DeepSeek.

## Where to look first when investigating
1. `pyproject.toml` + `.env.example` — deps, Python version, required env.
2. `apps/api/main.py` — real entrypoint and wire-up.
3. `agent/runtime/loop.py` + `state.py` — runtime contract used by every scenario.
4. `docs/superpowers/plans/2026-09-15-enterprise-agent-roadmap.md` — current stage + next steps.
5. `SECURITY.md` — security model and reporting channel (GitHub private vulnerability reporting, not public issues).