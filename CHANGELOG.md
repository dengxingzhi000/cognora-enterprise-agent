# Changelog

All notable changes to this project are documented here.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

Version numbers are cut from the roadmap, not derived automatically, so
0.1.0 → 0.2.0 is not "one more release" — read the entries.

## [0.6.0] — 2026-11-30

### Added

- HMAC-SHA256-V3 parity between Java BFF and Python runtime, including delegated
  platform-token hash, device id and idempotency key.
- Strict production startup/readiness gates for Postgres and DeepSeek, plus
  explicit K8s Secret/config injection.
- Role-derived knowledge ACL, strict pgvector wiring, versioned document
  management APIs, semantic embedding option, paragraph chunking, HNSW and
  optional Cohere reranking.
- Tenant/approval-bound expense workflow execute/resume APIs and BFF routes.
- Tenant/user-scoped conversation history, ContextAssembler injection, bounded
  async chat tasks, status/SSE endpoints and frontend async polling.
- Atomic Postgres request/token quotas, approval role/self-approval checks,
  persistent cross-replica traces and W3C traceparent propagation.
- Tenant-namespaced workflow checkpoints, exact approval-id binding, bounded
  async queues with owner leases, and credential/PII trace redaction.
- BFF permission-catalog entries for async chat, task status/history and expense
  workflow execution/resume; frontend recovery of the last async task.
- Ruff + mypy quality jobs and a Docker image build job in CI.
- Predictive assistance with intervention playbooks, a bootstrapped model,
  writing suggestions, feedback storage and closed-loop evaluation.

- Read-only AI analysis tools: `system.describe`, `system.analyze`,
  `workflow.list`, `workflow.get`, `workflow.analyze`, and `trace.explain`.
- A four-node LangGraph analysis subgraph (`collect → inspect_workflows →
  explain_trace → synthesize`) that returns evidence, risks, and recommendations
  from the real tool registry, compiled workflow graph, and tenant-scoped traces.
- Tenant metadata on in-memory traces; cross-tenant trace explanation returns
  `trace_not_found` without exposing trace contents.

### Changed

- Replaced the hand-written runtime loop with a required LangGraph
  `StateGraph`: `plan` and `execute` are real nodes, conditional edges enforce
  finish/pause/failure/iteration routing, and `loop.run` remains the synchronous
  public entrypoint. Policy, HITL, timeout, token accounting, and API behavior
  are unchanged. Only the Postgres checkpointer remains in the `langgraph`
  optional extra.
- Removed the hand-written expense executor, simulation adapter, custom
  checkpointer, idempotency/loop-detector engine, and `workflow/durable.py`.
  Runtime and expense workflows now use native LangGraph graphs, `interrupt`,
  MemorySaver/PostgresSaver, and Tenacity retries.
- Migrated the tool catalog to required LangChain Core `StructuredTool` with
  typed Pydantic argument schemas. Planner prompts and MCP input schemas are
  derived from the same tool definitions instead of separate hand-maintained
  catalogs.
- Replaced the custom Prometheus text renderer and memory metrics backend with
  the required official `prometheus-client` registry. OTel spans now use
  `start_as_current_span` context scopes directly.
- Bound first-round `/chat` tool calls with the same timeout as approved resume
  calls; timeouts return `failed/tool_timeout` and preserve request `ContextVar`
  values in the worker thread.
- Replaced tool-result string-prefix branching with structured observation
  outcomes (`success`, `error`, `unknown_tool`, `denied`, `approval_required`).
  Registry existence is checked separately, so a known tool raising `KeyError`
  remains an ambiguous execution error.
- Resume now fails closed on every non-success outcome. Confirmed clean failures
  release the approval back to `approved` for one retry; uncertain failures stay
  terminal.
- Write effects with `maybe_side_effect=true`, including reclaimed stale
  `started` rows, now return `manual reconciliation required` and cannot be
  replayed automatically. Only confirmed side-effect-free failures receive the
  single retry.
- The read-only `stuck_tool_effects.py` operator view now includes uncertain
  failed effects that require manual reconciliation.

### Testing

- Added first-call timeout, context propagation, structured outcome,
  known-tool `KeyError`, fail-closed resume, clean-retry, ambiguous-write,
  reconciliation-view, real-StateGraph runtime, native workflow checkpoint,
  StructuredTool schema, official Prometheus/OTel, system/workflow analysis,
  async/session/quota/trace and BFF regression tests. Bare Python 3.13 offline
  baseline: **498 passed, 31 skipped**.

## [0.5.9] — 2026-11-04

Recover stale `started` write-tool effects automatically instead of leaving a
permanent 409 that only a manual database edit can clear.

### Added

- `agent_tool_effect.last_error` (idempotent column + `ADD COLUMN IF NOT
  EXISTS`).
- Lazy stale reclaim: a `started` effect older than
  `AGENT_TOOL_EFFECT_STALE_SECONDS` becomes `failed` with
  `maybe_side_effect=TRUE` and the fixed `last_error`
  `stale started effect reclaimed`, returning it to the one-retry budget
  (`attempt < 2`). The predicate requires **all** of:
  `status='started'`, `updated_at` older than the stale window, and the approval
  no longer active (`status <> 'in_progress'`, `lease_until <= now()`, or the
  approval row is gone). A live approval lease always blocks reclaim.
- Default window derivation: `AGENT_TOOL_TIMEOUT_SECONDS` (120 s) +
  `AGENT_APPROVAL_LEASE_SECONDS` (300 s) = **420 s**. A tool is allowed 120 s;
  one lease on top ensures a crash right after a renewal has also lapsed
  before anything is unlocked. Lowering it unlocks sooner with more
  false-positive risk.
- Reclaim runs at startup and with every lazy `reclaim_expired_claims()` in
  resume — no host thread — and is idempotent (the conditional update hits 0
  rows the second time).
- `tool_effect_reclaimed_total` (memory backend and Prometheus `_counter`).
- Read-only operator view `scripts/ops/stuck_tool_effects.py`: tenant,
  approval, tool, first 8 chars of `args_hash`, status, attempt,
  `maybe_side_effect`, `updated_at`, and the approval's status/lease. It
  prints no plaintext args or results. Chosen over an admin endpoint because
  it adds no network/auth surface and works while the app cannot start.

### Testing

- Crash scene (`started` + stale + expired approval lease) is reclaimed to
  `failed(maybe_side_effect=true)`; the retry really executes (`invoked`
  goes 1 → 2) and the next attempt is 409.
- Negative case: stale `started` with an active approval lease is **not**
  reclaimed and retries stay 409.
- Two consecutive reclaim runs: the second returns 0 rows and the counter does
  not double-count.
- Metric check: `tool_effect_reclaimed_total` is 1 after one reclaim and the
  rendered `/metrics` text contains it.
- The operator view lists the stuck row and not the active one.
- v0.5.8's 36 gate cases stay green; the default 420 s window is far above
  test runtimes, so the existing "started → 409" case keeps its path.

### Known limitations

- Stale reclaim is a judgement, not proof: a genuinely slow tool whose approval
  lease lapsed looks identical to a crashed one.
- `maybe_side_effect=true` is information, not a rollback: the write may
  already have happened.
- A smaller `AGENT_TOOL_EFFECT_STALE_SECONDS` unlocks earlier but raises the
  chance of a false reclaim.

## [0.5.8] — 2026-11-04

Write-tool idempotency plus instance attribution: the covered crash replay
bound goes from "at most one" to **zero**, and lazy reclaim stops an instance
from reclaiming its own live lease.

### Added

- `agent_tool_effect`, unique on `(tenant_id, approval_id, tool_name, args_hash)`:
  `status` (`started` / `succeeded` / `failed`), `result_ref`, `attempt`,
  `maybe_side_effect`, `created_at`, `updated_at`. Resume reserves the row with
  `INSERT ... ON CONFLICT DO NOTHING` (`status='started'`) and only the
  reservation winner executes the tool:
  - `succeeded` → replay the stored `sha256:` result reference, **do not execute**;
  - `started` → **409 `tool execution already started`** (no parallel run);
  - `failed` → one retry (`attempt=2`); the third attempt is refused.
- `args_hash` is a stable serialization: recursive key sorting, volatile fields
  (`tenant_id`, request/trace ids, timestamps) removed, compact JSON, sha256.
  `result_ref` is a digest, never the raw tool payload.
- Tool timeout marks the effect `failed` with `maybe_side_effect=true`, so an
  ambiguous failure is distinguishable from a clean one.
- `agent_approval.claimed_by TEXT` (idempotent column + `ADD COLUMN IF NOT
  EXISTS`). Claim writes it, renew verifies it. `AGENT_INSTANCE_ID` supplies the
  value (default `hostname:pid`). Lazy reclaim skips the caller's **own live**
  lease via `AND NOT (claimed_by = $me AND lease_until > now())`; other
  instances' genuinely expired leases are still reclaimed. A conflict on the
  effect row releases the claim so the caller does not wait out the lease.
- `release()` returns a freshly claimed but unexecuted row to `approved` and
  clears `claimed_at` / `lease_until` / `claim_token` / `claimed_by`.

### Changed

- `pytest` gate adds `tests/test_tool_effect.py` next to the heartbeat,
  concurrency and kill/restart drills; "skipped is failure" still applies.

### Testing

- Same approval + same tool + same args retried after a simulated crash:
  second resume does **not** invoke the tool (`invoked == 1`) and returns
  `cached=true`, `executed=false`.
- A `started` placeholder left by a crash: second resume gets **409**, no
  parallel execution, row returned to `approved`.
- `failed` allows exactly one retry (`attempt=2`), the third is refused
  (`retry budget exhausted`).
- Different args hash to a different effect and each executes.
- `claimed_by`: own live lease is not reclaimed; another instance's expired
  lease is; own expired lease still is.
- Postgres repository verified for replay, retry and conflict.
- v0.5.7's 27 gate cases stay green; `invoked` assertions unchanged.

### Known limitations

- Zero replay applies to the **same approval + same tool + same args** only.
  Different args are a different effect, tools invoked outside this framework
  are unprotected, and a tool still running in an abandoned worker thread after
  a timeout is not stopped.
- `claimed_by` is instance attribution, **not** a distributed lock or cross-host
  fencing; two processes sharing `AGENT_INSTANCE_ID` or a paused host are
  unprotected.
- Heartbeat/reclaim tests still depend on wall-clock time.

## [0.5.7] — 2026-11-04

The heartbeat's companion fixes: a claimant identity, a tool-level deadline, a
startup margin check, and counters that make reclaim/lease-loss visible.

### Added

- `agent_approval.claim_token UUID` (idempotent column + `ALTER TABLE ... ADD
  COLUMN IF NOT EXISTS`). `claim()` generates a UUID and stores it; `renew()`,
  `complete()` and `fail()` all update with `AND claim_token = $token`. **0 rows
  affected** writes no terminal state and maps to **409 `approval lease lost`**.
  A claim on a row already held by someone else (`in_progress` with a live lease)
  is rejected with 409 and never overwrites the existing token.
- `AGENT_TOOL_TIMEOUT_SECONDS` (default **120 s**). SCM write calls normally
  return in seconds; 120 s covers retries and slow queries while stopping a stuck
  tool from holding `in_progress` forever. On expiry the response is **504
  `approved action timed out`**, the approval becomes `failed` with the fixed
  `last_error = "tool timeout"` (no stack/path), and the heartbeat stops in
  `finally`.
- Prometheus counters `approval_reclaimed_total`, `approval_lease_lost_total`
  and `approval_heartbeat_failed_total`. When `prometheus-client` is absent the
  in-memory backend still counts and renders the same Prometheus text at
  `/metrics` (no more 503).

### Changed

- `DEFAULT_HEARTBEAT_MAX_FAILURES` reduced from 3 to **2** (2 × lease/3 = 2/3
  lease < lease).
- Startup now validates `max_failures * interval < lease` and **fails fast**
  with a `HeartbeatConfigError` naming all three values. Chosen over silently
  shrinking the interval because this margin decides lease correctness: a
  visible misconfiguration is safer than a hidden, quieter heartbeat.

### Testing

No skips: the offline cases (threshold rejection, tool timeout, counters, the
frozen-heartbeat A/B scenario) and the Postgres concurrency/drill cases all run.
The gate keeps the "skipped is failure" rule.

- Frozen heartbeat: A claims and blocks in the tool; its lease is fast-forwarded,
  B reclaims and re-claims with a new token; A's `complete` returns **409** and
  the row's `status` / `consumed` / `claim_token` stay exactly at B's values.
- Stuck tool (6 s tool, 1 s timeout, 2 s lease): response 504, row `failed`
  with `last_error='tool timeout'`, never `in_progress` afterwards.
- Counters after one reclaim and one lost lease: `approval_reclaimed_total 1`,
  `approval_lease_lost_total 1`; after an injected renew failure:
  `approval_heartbeat_failed_total 1`, `approval_lease_lost_total 2`.
- v0.5.6's 13 gate cases stay green; `invoked` assertions unchanged.

### Known limitations (documented, not fixed here)

- Replay is bounded at **one per crash**; repeated crashes accumulate.
- The heartbeat/reclaim tests depend on wall-clock time and are regression
  guards, not logical invariants.
- Multi-instance ownership (`claimed_by`) is still not implemented.
- A timed-out tool runs on a worker thread that cannot be killed; the abandoned
  thread may finish in the background.

## [0.5.6] — 2026-11-04

Execution-time lease heartbeat. The v0.5.5 design only worked if the lease
exceeded the longest tool runtime; the lease is now renewed while the tool runs,
so that assumption is gone.

### Changed

- `LeaseHeartbeat` (background daemon thread, same sync stack as the FastAPI
  endpoints) starts right after a successful claim and is stopped in a
  `finally` after the tool returns or raises.
- Renewal is a conditional update:
  `UPDATE ... SET lease_until = now() + N WHERE id=? AND status='in_progress'
  AND lease_until > now()`. **0 rows** means the row was reclaimed elsewhere:
  the loop stops immediately and, after the tool finishes, the response is
  **409 `approval lease lost during execution`** instead of `done`/`failed`
  (writing either would overwrite another claimant's row).
- Transient database errors on renew are logged as warnings and counted; the
  loop keeps going until `AGENT_APPROVAL_HEARTBEAT_MAX_FAILURES` (module
  constant, default 3) consecutive failures, then declares the lease lost.
- `ApprovalRepository` gains `renew(approval_id, lease_seconds)` returning
  `bool` (Postgres: `rowcount > 0`; InMemory: status + live-lease check).

### Configuration

- `AGENT_APPROVAL_HEARTBEAT_ENABLED` (default `true`) — turning it off is the
  drill that proves a heartbeat-less lease still expires.
- `AGENT_APPROVAL_HEARTBEAT_INTERVAL_SECONDS` (default lease / 3; invalid
  values fall back to the derived value).
- Written to `.env.example` and both READMEs, including the multi-instance
  limitation (`claimed_by` / instance ownership is not implemented; with
  `AGENT_APPROVAL_RECLAIM_ON_RESUME=true` any instance may reclaim another
  instance's expired lease).

### Testing

CI gate (`Concurrency and kill/restart drills must run, not skip`), real
Postgres and real uvicorn, no skips:

- A 5 s tool under a 2 s lease is **not** reclaimed while running
  (`reclaim_expired_claims() == 0`), finishes `done`, `invoked=1`.
- With the heartbeat disabled the lease expires mid-run: reclaim succeeds,
  `complete` affects 0 rows, the first resume returns 409, and exactly one
  replay is allowed afterwards (`invoked=2`).
- A reclaimed row is never renewed (`renew()` returns `False`, heartbeat
  `lost=True`).
- 20 consecutive resumes (10 success + 10 failure) leave no heartbeat threads;
  thread count returns to the measured baseline.
- v0.5.5's 9 cases stay green; replay bound is still **≤ 1, not 0**.

### Not covered

- VM real-environment drills and multi-instance ownership (unchanged from
  0.5.5).
- Tool-level idempotency keys / an execution-result table — still the only way
  to get zero replay.
- `/chat` idempotency key (still not approved).

## [0.5.5] — 2026-11-04

Two-phase resume: **claim → execute → done/failed**, with a lease and lazy
reclaim. This removes the duplicate side effect that v0.5.4's drill quantified
(concurrent resume) and bounds post-crash replay to at most one.

### Changed

- `agent_approval.status` gains `in_progress` and `failed`. There was **no
  CHECK constraint** on the column, so the migration is additive only:
  `claimed_at`, `lease_until`, `last_error` are added inline and via
  `ALTER TABLE ... ADD COLUMN IF NOT EXISTS` in both `scripts/db/agent_schema.sql`
  and `ensure_schema`.
- `POST /chat/{task_id}/resume` now:
  1. lazily calls `reclaim_expired_claims()` (configurable),
  2. atomically `claim`s the approval (`approved` + `consumed=FALSE` →
     `in_progress` + lease); 0 rows → `ApprovalConflict` → **409**,
  3. executes the tool,
  4. on success sets `status='done'`, `consumed=TRUE`, `consumed_at=now()`,
  5. on tool/execution failure sets `status='failed'` and a **sanitized**
     `last_error` (tool name only; the exception text/stack stays in logs) and
     returns **502**; `failed` is terminal for resume.
- `ApprovalRepository` replaces `consume()` with `claim()` / `complete()` /
  `fail()` / `reclaim_expired_claims()`. `guarded_executor` accepts
  `in_progress` for the id it just claimed.

### Lease semantics

- `AGENT_APPROVAL_LEASE_SECONDS` (default `300`) — how long the claiming
  request owns the approval.
- `AGENT_APPROVAL_RECLAIM_ON_RESUME` (default `true`) — reclaim expired
  `in_progress` rows at the resume entry point, so no scheduler is required.
  A reclaim returns the row to `approved`, making one retry possible.

### Testing (real Postgres + real uvicorn, no skips in CI)

- Two concurrent resumes on one approval → exactly one **200**, one **409**,
  counter `invoked=1`.
- Kill mid-tool → row is `in_progress` with a live lease → retry **409**; after
  the lease expires (fast-forwarded in the drill) the reclaim allows exactly
  **one replay** (`invoked=2`, `finished=1`).
- Tool raises → `status='failed'`, `last_error` contains no `Traceback`,
  exception class or absolute path, and resume is rejected (**409**).
- Regressions: approve + resume → `done`/`consumed`, second resume **404**;
  kill while `WAITING_APPROVAL`; paused-task concurrent upsert stays one row.
- The existing gate still fails the job if any of these skip.

### Not covered

- VM real-environment drills and multi-instance / multi-process ownership are
  **still not exercised**; the drills run on a runner-local Postgres.
- Tool-level idempotency is not implemented: a crash mid-tool still permits one
  replay after the lease expires. The lease prevents concurrent double
  execution and immediate retries; it cannot undo a partially executed side
  effect.
- `/chat` still has no idempotency key.

## [0.5.4] — 2026-11-04

Kill/restart drills are now automated in CI against a real uvicorn process and
a real Postgres, on top of the v0.5.3 concurrency hardening.

### Added

- `tests/drill_app.py` — a test-only ASGI app that imports the production
  gateway unchanged and swaps just two seams: a deterministic planner (one
  `call_tool` to `payment.execute`, a HIGH_RISK tool that requires approval) and
  an instrumented tool implementation that appends `invoked` / `finished` lines
  to a counter file and can sleep on demand.
- `tests/test_kill_restart_drill.py` — boots `uvicorn drill_app:app` as a
  subprocess on a random free port with `AGENT_PG_DSN` pointed at the CI
  Postgres, waits for `/health`, drives the scenario, sends `SIGKILL` to the
  whole process group (`os.killpg`; `proc.kill()` off POSIX), restarts a brand
  new process, and asserts what survived:
  - **kill while `WAITING_APPROVAL`**: the `agent_paused_task` row survives,
    resume while still pending is a 409 (reachable, never 404), then
    approve + resume executes exactly once.
  - **kill mid-tool-execution**: the approval is left `approved` +
    `consumed=FALSE` — retryable, *not* the "consumed but no result" bad state;
    the retry replays the side effect, which the counter asserts (2 invocations).
  - **kill after approval, before resume**: the approved decision is durable,
    resume runs once, the paused row is deleted, and a second resume is a clean
    404 with no extra invocation.
- The CI gate is now "Concurrency and kill/restart drills must run, not skip":
  it runs both test files and fails the job if any case is skipped.

### Not covered

- The drills run against a runner-local Postgres and a single uvicorn process;
  **VM real-environment drills and multi-instance / multi-process ownership are
  still not exercised.**
- `resume` still executes the tool before `consume()`, so a crash mid-tool
  replays the side effect on retry (asserted by scenario 2). Making that
  two-phase is an API-semantics decision and was not taken here.
- `/chat` still has no idempotency key.

## [0.5.3] — 2026-11-04

Concurrency hardening for the HITL approval store, verified against a real
Postgres in CI.

### Fixed

- `ApprovalRepository.consume()` is now a single conditional update
  (`UPDATE ... SET consumed=TRUE, consumed_at=now() WHERE id=? AND consumed=FALSE
  AND status='approved'`). The row count decides the outcome, so two concurrent
  consumes cannot both succeed; the loser raises `ValueError("already consumed")`.
- `approve` / `reject` use `WHERE status='pending'` and raise `ApprovalConflict`
  when the row count is 0. `POST /approval/{id}/decide` maps that conflict to
  **409** instead of silently overwriting the first decision.
- `agent_approval.consumed_at` column added (idempotent `ADD COLUMN IF NOT
  EXISTS` in `scripts/db/agent_schema.sql` and `infrastructure/pg/schema.py`).
- In-memory implementation keeps the same semantics under a lock; no interface
  changes.

### Testing

- CI now starts a one-shot `postgres:16` service (trust auth, runner-local) and
  applies `scripts/db/agent_schema.sql`; `AGENT_TEST_PG_DSN` points the real-PG
  cases at it. A dedicated step fails the job if
  `tests/test_approval_concurrency.py` reports any skip.
- New cases: 4 threads consume one approval (exactly 1 wins), concurrent
  approve+reject (exactly 1 wins, the other gets `ApprovalConflict`), and 8
  threads upserting one `(tenant_id, task_id)` paused task (single row).
- Offline (`AGENT_TEST_PG_DSN` unset): the three concurrency cases skip; the
  rest of the suite is unchanged.

### Not covered

- **kill/restart drills are still not executed** (no reachable Postgres on the
  dev box or the VM at verification time), so `agent_paused_task` recovery after
  `kill -9` and `Command(resume=...)` after a restart remain unverified.
- Multi-instance / multi-process concurrency is not tested; only threads against
  one Postgres.
- `/chat/{task_id}/resume` still executes the tool *before* `consume()`, so two
  concurrent resumes can still both reach the tool call even though only one
  consume succeeds. Changing the ordering is an API-semantics decision and was
  not taken here.
- `/chat` has no idempotency key; retries still create one approval row per
  request. That is an API change, explicitly out of scope.

## [0.5.2] — 2026-11-03

Patch release: documentation verification boundaries plus two regression tests.

### Documentation

- README (EN/ZH) now separates **CI** coverage from **manual** verification in
  the conditional-capability table, so fixture tests are not presented as
  real-environment validation.
- Roadmap records v0.5.0/v0.5.1 as released, marks the OTLP exporter and the
  pgvector `5434` instance as manually verified, and updates the test matrix to
  include `193 passed, 0 skipped` against `db_agent_vector`.
- AGENTS.md corrects the supported Python range to 3.12/3.13, the gateway port
  to 8762, and the test-count matrix; it also states the CI/manual boundary.

### Testing

- Pin the API 500 response so an unexpected exception cannot echo
  `str(exc)` to the caller.
- Cover explicit OTLP protocol overrides (`grpc`, `http/protobuf`, `http`) and
  unknown-value fallback to the port heuristic, plus `grpc://` normalization.
- Bare install is now `185 passed, 8 skipped`; with extras `189 passed, 6 skipped`.
  The PG/pgvector rows remain the last manual measurements (192/1 and 193/0
  before these two tests) and are labelled as such in the README.

### Known limitations

- MCP is stdio-only (child process), not a resident HTTP service.
- OTLP spans reach a collector, but no vendor backend, alerting or retention
  policy is configured.
- PG/pgvector integration cases skip when `AGENT_TEST_PG_DSN` is absent.
- No kill/restart drill has been run; the PG checkpoint test only proves a new
  saver instance can resume, not a new process.

## [0.5.1] — 2026-11-03

### Added

- Optional `opentelemetry-exporter-otlp` in the `observability` group. A real
  OTLP span exporter is created only when both the package and
  `OTEL_EXPORTER_OTLP_ENDPOINT` are present; otherwise the in-memory Tracer
  remains active and the chosen path is logged. gRPC (4317) and HTTP (4318)
  endpoints are selected by port or `OTEL_EXPORTER_OTLP_PROTOCOL`.
- `python -m agent.mcp.server` starts the MCP server on stdio. MCP is
  intentionally child-process only; no HTTP daemon or long-running service is
  claimed.
- Real pgvector verification against `192.168.0.121:5434/db_agent_vector`
  (`vector 0.8.7`): `tests/test_rag.py` = 7 passed, full suite = 193 passed,
  0 skipped. Port **5433** is not used; it belongs to another project.

### Changed — dependency refresh

Runtime core (verified with 187 passed / 6 skipped after each batch):

| Package | Before | After |
| --- | --- | --- |
| fastapi | 0.141.1 | 0.162.0 |
| uvicorn[standard] | 0.53.0 | 0.54.0 |
| pydantic | 2.13.5 | 2.14.2 |
| pydantic-settings | 2.15.0 | 2.16.2 |
| openai | 3.14.0 | 3.42.1 |
| sqlalchemy | 2.0.54 | 2.1.6 |
| psycopg[binary] | 3.3.5 | 3.3.7 |
| starlette (transitive) | 1.6.0 | 1.10.0 |
| anyio (transitive) | 4.15.1 | 4.16.0 |

Optional/tooling:

| Package | Before | After |
| --- | --- | --- |
| mcp | 2.3.0 | 2.3.0 (already latest) |
| prometheus-client | 0.26.0 | 0.26.0 (already latest) |
| opentelemetry-api/sdk/exporter | 1.45.2 | 1.45.2 (already latest) |
| langgraph | 1.2.19 | 1.2.19 (already latest) |
| langgraph-checkpoint-postgres | 3.2.0 | 3.2.0 (already latest) |
| langchain-core (transitive) | 1.7.3 | 1.7.4 |
| redis | not installed | 8.1.0 |
| tiktoken | not installed | 0.14.0 |
| pytest | 9.1.1 | 9.2.0 |
| pytest-asyncio | 1.4.0 | 1.4.1.post1 |

Held:

- `uuid_utils` stays at **0.19.0** (latest 1.2.0) because `langsmith 0.14.17`
  requires `uuid-utils<1.0,>=0.12.0`; upgrading it breaks the LangGraph stack.
- `pip` itself stays at 25.3 (26.3 available); it is tooling, not a project
  dependency, and is not part of the application environment contract.

## [0.5.0] — 2026-11-03

### Added

**HITL round trip**

- `POST /approval/{approval_id}/decide` records an approve/reject decision
  (404 unknown, 403 cross-tenant, 409 already decided).
  `POST /chat/{task_id}/resume` then executes the single approved action and
  closes the task, or cancels it when the approval was rejected.
- `ApprovalStore.consume` marks an approval single-use, and
  `guarded_executor(..., approved_approval_id=...)` only lets that one matching
  `tool` + `args` pair through the policy gate.

**Episodic memory**

- `agent/memory/episodic.py`: every `AgentTask` status transition is written to
  `memory_episodic`. Cross-task recall scores by task type, tool names and
  2-gram/keyword overlap, with tenant isolation. Uses the existing connector
  when configured; otherwise an in-process list keeps offline tests working.
- `EpisodicMemoryProvider` is now part of the default context providers and
  formats recalled episodes as "类似历史任务".

**Durable approval / paused-task state**

- `security/approval.py` now has an `ApprovalRepository` interface with
  InMemory and Postgres implementations (`agent_approval`).
- `agent/runtime/paused_tasks.py` persists the whole `AgentState` (including
  the `AgentTask` snapshot) per `(tenant_id, task_id)` in `agent_paused_task`.
- New `scripts/db/agent_schema.sql`; the DDL is also idempotently applied by
  `infrastructure/pg/schema.py`.
- No `AGENT_PG_DSN` ⇒ automatic in-memory fallback, so local development and CI
  never need a database. `PG_DSN`/`POSTGRES_DSN` remain legacy MemoryStore
  configuration and do **not** activate agent persistence.

**MCP server stub**

- `agent/mcp/server.py` exposes `metrics.get`, `logs.search` and `git.diff`
  through the existing Tool Registry, with MCP-shaped content results.
- `mcp` is an optional dependency group (`pip install -e .[mcp]`). Without it,
  the pure spec/call helpers still work; `build_server` raises
  `MCPUnavailable` instead of crashing the package import.

**RAG embedding / vector retrieval / rerank**

- `knowledge/embedding.py`: deterministic local feature-hashing embeddings,
  no model or network required.
- `knowledge/vector_index.py`: in-memory cosine index plus weighted lexical +
  vector rerank.
- `knowledge/store.py` now applies tenant/permission filtering **before**
  vector recall and then reranks; the old lexical behaviour stays available.
- Optional `knowledge/pgvector_store.py` behind `RAG_PGVECTOR_ENABLED=1` and a
  DSN. It falls back to the in-memory store when the extension is absent.

**Observability**

- `GET /metrics` with `prometheus-client` (optional group `observability`).
  Without the package it returns 503 and a message instead of failing startup.
- `observability/otel.py` adapts trace events to OpenTelemetry spans when the
  SDK is installed; the in-memory `Tracer` remains the fallback.

**LangGraph real graph**

- `workflow/checkpoint.py` handles the context-manager `PostgresSaver`
  (`from_conn_string`), adds a connect timeout and closes the connection.
- Resume uses `Command(resume=...)` on LangGraph 1.x and survives the
  `__interrupt__` value that `PostgresSaver` writes into `__root__`.
- Real `StateGraph` tests cover the auto path, pause/resume with a memory
  saver, and PG checkpoint write/read/resume with `AGENT_TEST_PG_DSN`.

**Scenario implementations**

- `review_contract` accepts a dict or a JSON file, validates required fields,
  produces structured `findings` (risky clause / amount threshold), retrieves
  policy from the knowledge base and calls `scm.supplier.get` only when a
  supplier id is supplied.
- `analyze_sales` aggregates the repo fixture `workflow/data/sales_week.json`
  (GMV, orders, AOV, failed payments, per-category change), adds metrics and
  knowledge tool calls, and returns a structured report. Missing/empty data
  returns `insufficient_data` instead of inventing numbers.

### Changed

- `PGConnector` normalises `postgresql://` DSNs to the installed psycopg 3
  driver and translates `?` placeholders to SQLAlchemy named parameters, so
  real-Postgres reads/writes work instead of only the in-memory connector.
- `ApprovalStore` and `PausedTaskStore` are module-level singletons in
  `apps/api/main.py`, backed by repositories rather than raw dicts.
- `AgentTask.to_dict()` now includes `created_at`/`updated_at` so paused tasks
  can be reconstructed after a restart.

### Quality

- Bare `pip install -e .`: **183 passed, 8 skipped**. The skips are the
  real-Postgres/pgvector integration tests (`skipif` on `AGENT_TEST_PG_DSN` /
  extension availability) plus optional-dependency probes (`langgraph` module,
  `mcp`, and `prometheus-client`).
- With the optional `.[observability,langgraph,mcp]` extras (no DSN):
  **187 passed, 6 skipped** — only the DSN/pgvector integration tests skip.
- With `AGENT_TEST_PG_DSN=postgresql://<user>:<password>@192.168.0.121:5432/db_agent`:
  **192 passed, 1 skipped** — the only skip is pgvector because the VM's
  Postgres image has no `vector` extension.
- New test files: `test_episodic.py`, `test_approval_persistence.py`,
  `test_agent_pg_integration.py`, `test_mcp_server.py`, `test_rag.py`,
  `test_observability_optional.py`, `test_langgraph_real.py`,
  `test_scenarios_real.py`.

### Activation conditions (not "production ready")

- Postgres approval/paused state: `AGENT_PG_DSN` to `db_agent` + schema SQL.
- MCP server: install the optional `mcp` group.
- Prometheus: install `prometheus-client`; OTel: install `opentelemetry-*`.
- LangGraph: install the optional `langgraph` group; PG checkpoint additionally
  needs `langgraph-checkpoint-postgres` and a DSN.
- pgvector: install the `vector` extension in the database and set
  `RAG_PGVECTOR_ENABLED=1`.
- Real SCM scenario data: set `SCM_GATEWAY_URL`; without it the tools keep their
  documented mock behaviour.

### Still deferred

- Multi-process approval/paused state is only as durable as the configured
  Postgres; no Redis/Kafka outbox has been added.
- OTLP exporter/collector deployment is not included.
- pgvector integration test cannot pass on the current VM until the extension is
  installed; the fallback path is covered.
- A full "kill the process, start a new process, resume" test still needs a
  separate harness; the new-saver-instance resume is tested.

## [0.4.1] — 2026-09-18

SCM Integration v2 plus the closed HITL loop. Closes seven gaps from the
v0.4.0 roadmap against a live scm-platform backend.

### Added

- **Write tools registered.** `scm.order.cancel` and `scm.stock.adjust` join
  `scm.purchase.create`. All three are placeholders that return a
  `"need approval: …"` result; registering them stops the planner from
  emitting a name the registry has never seen.
- **Retry on 5xx / `ConnectError` / `Timeout`.** `ScmClient.get` retries once
  with configurable backoff (`SCM_RETRY_BACKOFF_SECONDS`, default 0.3 s) and
  never raises.
- **`run_it_ops` scenario.** `workflow.scenarios` stitches `metrics.get`,
  `logs.search`, and `scm.order.get` into an IT-operations diagnostic path —
  the first of the three roadmap scenarios.
- **`/chat` surfaces `approval_id`.** The payload now exposes `approval_id`,
  `approval_tool`, and `approval_args` when the Runtime ends paused.
- **`scm.supplier.get` plus the `review_contract` supplier hook.** Real
  supplier risk data reaches contract review.
- **`scm_call` / `scm_result` trace events.** A `contextvar`-based hook fires
  whenever `scm_trace_id` is set by `/chat`.
- **`tenant_map` validation.** Bad JSON, an empty dict, or an unknown tenant
  now warns and falls back instead of dropping silently.

### Fixed

A final code review caught one **blocking** defect: the production `/chat`
path never reached `guarded_executor`, so the policy gate was inert in the
deployed gateway even though unit tests passed. Fixed by injecting the
executor as a lambda, plus one real integration test.

### Quality

- 3 PRs (#17, #18, #19), 28 new tests, 128 passing on Python 3.12 and 3.13.

### Deferred to v3

- `/approval/{aid}/decide` HTTP endpoint
- `ApprovalStore` persistence to Postgres
- `/chat/{task_id}/resume` from a paused state
- LangGraph refactor

## [0.4.0] — 2026-09-16

`AgentTask`, `Counter`, and `Pricing`.

### Added

- `AgentTask` dataclass with a uuid4 id and a state machine over
  pending / running / paused / done / failed / cancelled, a 50-entry history
  cap, an invalid-transition guard, and `attach_checkpoint`.
- `Counter` (tiktoken-first, heuristic fallback) and `Pricing`
  (`deepseek-chat` defaults, env-overridable).
- The loop auto-wraps `AgentState` → `AgentTask`, records tokens each round,
  and emits `task_status_changed` trace events.
- Planner and executor exceptions now produce a `failed` transition, so the
  state machine always converges.

### Changed

- `/chat` exposes `task_id`, `token_usage`, and `cost`.

### Quality

- 91 tests passed (78 baseline + 13 new); CI green on 3.12 and 3.13.

### Known follow-ups

- `Tracer._shared` thread safety, before async arrives
- `AgentState.status` redundancy against `AgentTask.status` (Stage 8 refactor)
- `AgentTask` auth and identity
- Carried over from v0.2.0: real-PG kill-process restore across restarts

## [0.3.0] — 2026-09-16

Context engineering and the five-layer memory model.

### Added

**Context — nine-layer assembly, budget, compression**

- Tiktoken-accurate counting with a heuristic fallback; `TokenBudget` with
  priority-based dropping; system and task layers are never dropped.
- Six base providers (System, Task, Conversation, Observation, RAG,
  ToolTrace), three memory providers (User, Org, Conversation), one
  placeholder (Episodic).
- Dependency-free extractive summarisation, triggered above 0.8 × available,
  keeping the most recent turns per layer; the original text is preserved in
  state for the durable path.
- RAG score tiering with a 40–60 clamp, NaN/inf hardening, and unique ids for
  same-named chunks so a dedup pass cannot delete the wrong one.
- Loop wiring: the planner receives the assembled window plus a defensive
  copy; executor and state see the full set.
- `context_quality_gate` asserts usage ≤ 0.7 × baseline with an unchanged
  decision.

**Memory — five interfaces, Postgres primary, in-memory fallback**

- `infrastructure/pg/connector.py`: `InMemoryConnector` for dev and CI plus
  `PGConnector` (pool size 5, `pool_pre_ping`, retries at 1 s / 2 s / 4 s,
  healthcheck).
- `infrastructure/pg/schema.py`: idempotent DDL for five tables plus four
  tenant indexes.
- `agent/memory/store.py`: tenant enforced, `'*'` permission rejected, SQL
  pushdown with `ORDER BY updated_at DESC LIMIT`, warn on outage.
- `agent/context/memory_providers.py`: outage raises `MemoryOutage` and the
  assembler transparently skips the layer.

### Quality

- 70 → 78 tests, passing offline via the `PG_OFFLINE` fallback. CI green on
  3.12 and 3.13. No hardcoded secrets.

### Known follow-ups

- `AgentTask` field wiring
- A real `EpisodicMemoryProvider`
- `@app.on_event("startup")` → lifespan handler
- Replacing the in-memory Tracer with OTel / Prometheus
- Carried over: real-PG kill-process restore (database name TBD)

## [0.2.0] — 2026-09-16

Durable checkpointing.

### Added

- Checkpointer that prefers Postgres and falls back to memory, honouring
  `PG_DSN`.
- Durable expense graph: `thread_id` pause and resume, `interrupt`, and a
  dual-write to `ApprovalStore`.
- Node-level guards: 5 s timeout, 3 retries, 1 s / 2 s / 4 s backoff,
  idempotency keys, loop limit of 8, and fault-chain tracing.

### Quality

- 34 → 43 tests; CI green on 3.12 and 3.13.

### Known limitations

Stated honestly in the release: the real-PG and LangGraph paths were verified
by mock shape only. Kill-process restore against a real database is still
pending database-name confirmation. `langgraph` and `redis` remain optional
dependencies so the offline path stays green.

## [0.1.0] — 2026-09-15

First usable milestone: the hand-built Agent Runtime end to end, TDD, 34
tests.

### Added

- Stage 0 — scaffolding and the FastAPI gateway
- Stages 1/1b — `AgentState`, the Planner/Executor loop, DeepSeek planner
- Stage 2 — Tool Registry plus the four ops tools (metrics, logs, git, db)
- Stage 3 — enterprise RAG with hard tenant and permission filtering
- Stage 4 — five-layer memory (Conversation, Task, User, Org, Episodic)
- Stage 5 — `PolicyEngine` and `ApprovalStore`
- Stage 6 — deterministic workflow (auto-approve or route to a human)
- Stage 7 — `Tracer` and `Evaluator` (TaskSuccess, PolicyViolation)
- Stage 8 — LangGraph alignment layer and the three scenarios

### Changed

The gateway port moved from `:8761` to `:8762` in v0.2.0 so it does not
collide with the scm-platform gateway, which also uses 8761. `.env.example`
now carries `AGENT_PORT=8762` and `SCM_GATEWAY_URL=http://localhost:8761`.

[Unreleased]: https://github.com/dengxingzhi000/cognora-enterprise-agent/compare/v0.6.0...HEAD
[0.6.0]: https://github.com/dengxingzhi000/cognora-enterprise-agent/compare/v0.5.9...v0.6.0
[0.5.1]: https://github.com/dengxingzhi000/cognora-enterprise-agent/compare/v0.5.0...v0.5.1
[0.5.0]: https://github.com/dengxingzhi000/cognora-enterprise-agent/compare/v0.4.1...v0.5.0
[0.4.1]: https://github.com/dengxingzhi000/cognora-enterprise-agent/compare/v0.4.0...v0.4.1
[0.4.0]: https://github.com/dengxingzhi000/cognora-enterprise-agent/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/dengxingzhi000/cognora-enterprise-agent/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/dengxingzhi000/cognora-enterprise-agent/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/dengxingzhi000/cognora-enterprise-agent/releases/tag/v0.1.0
