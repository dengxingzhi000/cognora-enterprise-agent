<div align="center">

[English](./README.md) · **简体中文**

# Cognora Enterprise Agent

### 基于 LangGraph 的 AI 运维 Agent：持久化 HITL、Tools/MCP、RAG 与可观测工作流。

**一个 FastAPI 网关。真正的 LangGraph StateGraph 运行时。无需云账号、无需付费依赖、无需任何凭据即可跑通离线路径。**

[![Build](https://img.shields.io/github/actions/workflow/status/dengxingzhi000/cognora-enterprise-agent/ci.yml?branch=master&style=flat-square&logo=github&label=build)](https://github.com/dengxingzhi000/cognora-enterprise-agent/actions)
[![Release](https://img.shields.io/github/v/release/dengxingzhi000/cognora-enterprise-agent?style=flat-square&label=v0.6.0)](https://github.com/dengxingzhi000/cognora-enterprise-agent/releases/tag/v0.6.0)
[![Python](https://img.shields.io/badge/python-3.12%20%7C%203.13-3776AB?logo=python&logoColor=white&style=flat-square)](https://www.python.org/)
[![License](https://img.shields.io/badge/license-Apache%202.0-blue?style=flat-square)](./LICENSE)

**[快速开始](#快速开始) · [能力亮点](#能力亮点) · [技术栈](#技术栈) · [架构](#架构) · [覆盖场景](#覆盖场景) · [包结构](#包结构) · [运维](#运维) · [FAQ](#faq) · [文档](#文档)**

<code>pip install -e . && uvicorn apps.api.main:app --port 8762</code>

</div>

> [!IMPORTANT]
> **离线路径才是默认路径。** 没有 `AGENT_PG_DSN` 时，审批与挂起任务在内存中，Episodic 记忆退回进程内列表，未配置的 SCM/运维工具返回结构化 `UNSUPPORTED_TOOL`，不会伪造观测数据。LangGraph、LangChain Core、Tenacity 与 Prometheus client 是必需的进程内依赖；Postgres 持久化、Postgres checkpointer、MCP、OpenTelemetry 导出与 pgvector 仍为可选能力。`AGENT_STRICT_PERSISTENCE=true` 同时要求 Postgres 与 pgvector。

---

企业级 Agent 做 demo 很容易，做可运维很难。Demo 是一条 prompt 加一次工具调用；真正难的是工具超时、写操作需要审批、进程重启、同类故障再次出现，以及模型要在精确制度检索和改述问题之间做选择时，系统还能不能给出可解释的结果。

本仓库是一个可运行的参考实现：核心运行时是编译后的 LangGraph `StateGraph`，`plan` 与 `execute` 是真实图节点，条件边负责继续、结束、HITL 挂起与迭代上限；工具统一使用带 Pydantic 参数模型的 LangChain Core `StructuredTool`，同一套 schema 同时供 Planner 提示词与 MCP server 使用；报销工作流也是单一原生 StateGraph，使用 `interrupt` 和 MemorySaver/PostgresSaver checkpoint，节点重试由 Tenacity 提供。提供 DSN 时审批、挂起任务与 checkpoint 落 Postgres；检索保持本地确定性；可观测由内存 Tracer、官方 Prometheus 指标与可选 OpenTelemetry span 组成。

所有东西都能本地跑。`pip install -e .`，启动 Uvicorn，网关就在 8762；不需要云账号，也没有付费依赖。

## 快速开始

> [!NOTE]
> **不配 DSN、不配 key、不启外部服务也能跑。** `DEEPSEEK_API_KEY` 为空时 planner 退回 `echo`；未配置的 SCM/运维工具明确返回不可用，而不是编造结果。本地演示可用 `AGENT_ENABLE_MOCK_TOOLS=1` 显式开启确定性 fixture。

### 前置条件

- **Python 3.12 / 3.13**
- **Postgres 14+**（仅在需要持久化审批、挂起任务、Episodic 或 LangGraph checkpoint 时）
- **不需要 Node.js、Docker、Nacos、Maven**

### 1. 安装

```bash
python -m venv .venv
# Windows
.\.venv\Scripts\activate
# Linux / macOS
source .venv/bin/activate

pip install -e .
```

可选能力组：

```bash
pip install -e ".[mcp]"                 # MCP server
pip install -e ".[observability]"       # OpenTelemetry SDK/API + OTLP exporter
pip install -e ".[langgraph]"           # LangGraph 工作流的 Postgres checkpointer
pip install -e ".[mcp,observability,langgraph]"
```

### 2. 配置（可选）

```bash
copy .env.example .env    # Windows
cp .env.example .env      # Linux / macOS
```

`DEEPSEEK_API_KEY` 留空是合法配置，会使用确定性 `echo` planner。`AGENT_PG_DSN` 不要写进仓库文件，只在 shell 或部署环境中注入。

### 3. 启动

```bash
uvicorn apps.api.main:app --port 8762 --reload
```

打开 <http://localhost:8762/docs> 查看 OpenAPI。`GET /health` 返回 `{"status":"ok","stage":1}`。

### 4. 验证

```bash
pytest -q
# Python 3.13：498 passed, 31 skipped
```

可选依赖与真实 Postgres 的精确数字见[测试](#测试)。

### 接口

| Method | Path | 用途 |
| --- | --- | --- |
| `GET` | `/health` | 存活探针 |
| `GET` | `/ready` | 严格模式下 Postgres/DeepSeek 依赖就绪检查 |
| `GET` | `/metrics` | 由官方 `prometheus-client` registry 渲染 Prometheus 文本指标 |
| `GET` | `/docs` | OpenAPI UI |
| `POST` | `/chat` | 同步运行 Agent 任务 |
| `POST` | `/chat/async` | 提交有界后台任务并返回 `task_id` |
| `GET` | `/tasks/{task_id}` | 租户/用户隔离的异步任务状态 |
| `GET` | `/tasks/{task_id}/events` | 异步任务 SSE 状态流 |
| `GET` | `/chat/sessions/{session_id}` | 租户/用户隔离的会话历史 |
| `POST` | `/approval/{approval_id}/decide` | 审批通过/驳回挂起任务等待的审批单 |
| `POST` | `/chat/{task_id}/resume` | 执行已批准的那一个动作；被驳回则取消任务 |
| `GET/POST/DELETE` | `/knowledge/documents...` | 按角色管理知识文档（列表、详情、录入、删除） |
| `POST` | `/knowledge/documents/preview` | 粘贴文本的分片预览（不写库、不向量化） |
| `POST` | `/knowledge/documents/upload` | 文件上传：抽取 → 暂存 → 分片预览 |
| `POST` | `/knowledge/imports` | 提交暂存文档做异步导入（`202` + `job_id`） |
| `GET` | `/knowledge/imports/{job_id}` | 租户隔离的导入进度与逐文件结果 |
| `GET` | `/knowledge/search` | 按角色检索知识 |
| `POST` | `/workflows/{name}/runs` | 运行已校验的只读场景工作流 |
| `POST` | `/workflow/expense/execute` | 启动持久化、审批绑定的报销工作流 |
| `POST` | `/workflow/expense/{thread_id}/resume` | 审批通过后恢复报销工作流 |

### 环境变量

所有值都有可运行的离线默认值。密钥只放在环境里，绝不提交：

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `DEEPSEEK_API_KEY` | 空 | DeepSeek key；为空时使用 `echo` planner |
| `DEEPSEEK_BASE_URL` | `https://api.deepseek.com` | OpenAI 兼容端点 |
| `DEEPSEEK_MODEL` | `deepseek-chat` | 模型 id，也是成本计价的 key |
| `SCM_GATEWAY_URL` | 未设置 | 未设置 ⇒ SCM 工具返回结构化不可用结果；设置后才走委托身份的真实 REST |
| `SCM_AUTH_URL` | `http://localhost:8106` | cognora-aura-platform auth 服务 |
| `SCM_USERNAME` / `SCM_PASSWORD` | 空 | cognora-aura-platform 凭据 |
| `SCM_TENANT_MAP` | `{"t1":"tenant_001"}` | 把 Agent 的 `tenant_id` 映射到 SCM 的 `tenant` 参数 |
| `SCM_TIMEOUT_SECONDS` | `5` | 单请求超时 |
| `AGENT_PORT` | `8762` | 网关端口 |
| `AGENT_PG_DSN` | 未设置 | **唯一开关**：审批、挂起任务、Episodic 记忆、checkpoint；指向 `db_agent` |
| `AGENT_PG_OFFLINE` | 未设置 | 无论 DSN 如何都强制 Agent 持久化与 MemoryStore 离线 |
| `AGENT_APPROVAL_LEASE_SECONDS` | `300` | resume 原子 claim 审批后的基础租约（秒）；执行期心跳会持续续期，因此不再需要大于最大工具时长 |
| `AGENT_APPROVAL_HEARTBEAT_ENABLED` | `true` | 执行期租约心跳开关；`0`/`false` 关闭（演练「心跳缺席仍会过期」用） |
| `AGENT_APPROVAL_HEARTBEAT_INTERVAL_SECONDS` | 租约 / 3 | 续期间隔覆盖值；不设置则按租约推导，非法值回落推导值。启动时若 `2 * interval >= 租约` 直接失败（见下文） |
| `AGENT_APPROVAL_RECLAIM_ON_RESUME` | `true` | resume 入口是否惰性回收过期的 `in_progress` claim |
| `AGENT_TOOL_TIMEOUT_SECONDS` | `120` | 单次工具执行超时（秒）。SCM 写接口通常数秒返回；120 秒覆盖重试与慢查询，同时避免卡死工具永久占用 `in_progress` |
| `AGENT_TOOL_EFFECT_STALE_SECONDS` | 工具超时 + 租约（默认 `420`） | `started` 写工具 effect 的过期窗口，且只有对应审批不再持有活跃租约时才会被回收。默认推导：`AGENT_TOOL_TIMEOUT_SECONDS`（120）+ `AGENT_APPROVAL_LEASE_SECONDS`（300）= 420 秒。调小会更早解锁崩溃遗留，也更容易把慢但仍存活的工具误判为卡死 |
| `AGENT_INSTANCE_ID` | `hostname:pid` | claim 写入 `claimed_by` 的实例标识；claim/续期使用它，惰性回收据此避免回收本实例未过期的租约 |
| `AGENT_TEST_PG_DSN` | 未设置 | 真实 Postgres 集成测试的 opt-in 开关；应用本身不读取 |
| `RAG_EMBEDDING_PROVIDER` | `hashing` | 本地确定性 embedding，无外部模型 |
| `RAG_PGVECTOR_ENABLED` | 未设置 | `1` 开启 pgvector（需要 `vector` 扩展与 DSN）；严格持久化模式必开 |
| `RAG_PGVECTOR_DSN` | 未设置 | pgvector DSN；依次回退 `AGENT_PG_DSN` / `PG_DSN` / `POSTGRES_DSN` |
| `AGENT_KNOWLEDGE_SEED_TENANT_ID` | 未设置 | 显式租户种子；只补缺失文档，不覆盖管理员修订 |
| `AGENT_ENABLE_MOCK_TOOLS` | false | 仅本地演示的 metrics/logs/git/db fixture；生产必须关闭 |
| `AGENT_TASK_WORKERS` | `4` | 本地异步 worker 数 |
| `AGENT_TASK_QUEUE_SIZE` | workers × 4 | 有界本地调度队列；PostgreSQL 持久化可恢复任务 |
| `AGENT_TASK_LEASE_SECONDS` | `600` | 持久化任务租约，执行期间续期，过期 owner 被 fencing |
| `AGENT_PLANNER_MAX_TOKENS` | `300` | 单次 planner 最大输出；聊天配额按有界最坏值预留 |
| `AGENT_INTERNAL_MAX_BODY_BYTES` | `1048576` | 签名认证前的请求体上限 |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | 未设置 | 安装 observability 组后启用真实 OTLP exporter；未设置时保持内存 Tracer |
| `POSTGRES_DSN` / `PG_DSN` | 未设置 | **仅旧版**五层 MemoryStore；不会开启 Agent 持久化 |
| `CONTEXT_BUDGET_TOKENS` | `8000` | 上下文总预算 |
| `CONTEXT_RESERVED_TOKENS` | `1000` | 为回复保留的空间 |
| `CONVERSATION_KEEP_RECENT` | `3` | 保留的原样对话轮数 |
| `OBSERVATION_KEEP_RECENT` | `5` | 保留的原样观察条数 |
| `SCM_RETRY_BACKOFF_SECONDS` | `0.3` | 5xx / `ConnectError` / `Timeout` 单次重试前等待 |

> [!WARNING]
> **凭据绝不入库。** `.env.example`、README 与 `scripts/db/agent_schema.sql` 里的示例只使用 `<user>` / `<password>` 占位符。真实 DSN 由部署环境注入。`AGENT_PG_DSN` 是 Agent 持久化的唯一开关；`PG_DSN` / `POSTGRES_DSN` 是旧 MemoryStore 配置，不会开启 Agent 持久化。

## 能力亮点

| 图标 | 能力 | 说明 |
| --- | --- | --- |
| 🔁 | **Agent 循环** | LangGraph `StateGraph`，Planner → Executor → Observation 节点 + 条件路由，最多 8 轮，显式 `Finish` / `call_tool` 合约 |
| 🧰 | **工具注册表** | 内置运维工具、SCM REST 工具与 MCP 共用一条分发路径 |
| 🧩 | **MCP server** | `metrics.get`、`logs.search`、`git.diff`，MCP 形状结果；`mcp` 为可选依赖 |
| 🛡️ | **Policy** | 读 ⇒ allow，写 ⇒ 需审批，未知 ⇒ deny；跨租户写直接拒绝 |
| ✋ | **持久化 HITL** | 两阶段审批（原子 claim → 执行期心跳续期 → done/failed，租约 + 惰性回收）；挂起 `AgentState` 在 `AGENT_PG_DSN` 指向 `db_agent` 时可跨重启 |
| 🧠 | **记忆** | 五层记忆 + 真实 Episodic 检索（任务类型、工具、词面相似度）；排序前先做租户隔离 |
| 📚 | **检索** | 确定性 hashing embedding + 内存余弦索引 + 词面/向量加权 rerank；pgvector 可选 |
| 🔀 | **工作流** | 原生 LangGraph 报销图、`interrupt`/checkpoint 暂停恢复、Tenacity 重试、可选 PostgresSaver |
| 🔎 | **分析** | 只读系统/工作流/trace 工具与 LangGraph 分析子图，返回证据、风险和建议 |
| 📉 | **可观测** | 内存 Tracer、官方 Prometheus `/metrics`、可选 OTel span 适配 |
| 🧪 | **场景** | IT 运维、合同合规、销售分析使用真实 dict/JSON fixture；缺数据返回 `insufficient_data` |
| 🧾 | **Agent 任务** | 状态机、token 用量、按模型计价、状态历史环形缓冲 |
| 🔒 | **安全** | 明确 Policy 层；不把原始异常文本直接返回；租户隔离 repository |

## 已实现 / 需要条件才生效

| 状态 | 能力 | 激活条件 | 验证状态 |
| --- | --- | --- | --- |
| **始终可用** | LangGraph runtime、LangChain StructuredTool 工具目录、官方 Prometheus 指标、Policy/HITL 状态机、本地 hashing RAG、内存 Episodic、内存审批/挂起任务、内存 Tracer、fixture 场景 | 只需 `pip install -e .` | CI（单测/fixture） |
| **条件生效** | 持久化审批 / 挂起任务 / Episodic / checkpoint | `AGENT_PG_DSN` 指向 `db_agent`（5432），并已执行 schema | CI：真实 PG 并发、租约心跳/回收与 kill/restart 演练 |
| **条件生效** | pgvector 后端 | `RAG_PGVECTOR_ENABLED=1` + 带 `vector` 扩展的 Postgres。已验证测试实例是 `192.168.0.121:5434/db_agent_vector`（`extversion=0.8.7`）；**不要用 5433**，那是另一个项目的容器 | 真实实例已手动验证（5434，vector 0.8.7）；CI 只走内存索引 |
| **条件生效** | MCP server | `pip install -e ".[mcp]"`；`python -m agent.mcp.server` 仅 stdio | 工具注册有 CI 单测；stdio 启动为手动验证，不是常驻 daemon |
| **条件生效** | OTLP spans | `pip install -e ".[observability]"` + `OTEL_EXPORTER_OTLP_ENDPOINT`（gRPC 4317 / HTTP 4318）；未设置保持内存 Tracer | exporter 接线有 CI 单测；真实 collector 投递已手动验证（4317/4318，指标出口 8889）；无厂商后端 |
| **条件生效** | LangGraph Postgres checkpoint | `pip install -e ".[langgraph]"` 安装 `langgraph-checkpoint-postgres`；还需 `AGENT_PG_DSN` | 核心图测试在 CI 运行；PG checkpoint 为手动验证，无 DSN 时 skip |
| **条件生效** | 真实 SCM 工具 | `SCM_GATEWAY_URL` + 认证配置；否则明确返回不可用 | CI 验证不可用路径；真实 gateway 需部署环境联调 |
| **未声称** | 生产 collector/告警、OTLP 后端保留、MCP HTTP daemon；VM 真实环境演练、跨主机归属、exactly-once 副作用 | CI 演练使用 runner 本机 Postgres 与单进程有限重启；`claimed_by` 是实例归属而非分布式锁，`agent_tool_effect` 只覆盖经本框架调用的写工具 | — |

**验证口径：**「CI」表示每次绿色构建都会实际执行该路径；「手动」表示只在表中实例上跑过一次，CI 不会重复。手动结果不等于 CI 保证。

## 技术栈

| 层 | 组件 |
| --- | --- |
| **运行时** | Python 3.12 / 3.13、FastAPI、Uvicorn、Pydantic、LangGraph |
| **Agent** | LangGraph `StateGraph` planner/executor 节点、`AgentTask` 状态机、token/成本核算 |
| **LLM** | DeepSeek（OpenAI 兼容）+ 确定性 `echo` 兜底 |
| **工具** | LangChain Core `StructuredTool`、Pydantic 参数 schema、SCM REST 适配、可选 MCP server |
| **RAG** | 角色 ACL 知识服务；hashing 或 OpenAI 兼容语义 embedding；段落/字符切分；加权或 Cohere rerank；严格可选 pgvector + HNSW |
| **记忆** | User / Org / Conv / Task / Episodic 五层 + 租户/用户/会话历史 |
| **持久化** | PostgreSQL + psycopg 3 + SQLAlchemy，覆盖审批、任务、会话、配额、trace 与 checkpoint；无 DSN 时 InMemory |
| **工作流** | 原生 LangGraph `StateGraph` + `interrupt`；Tenacity 重试；租户/审批绑定执行恢复；MemorySaver 与可选 `PostgresSaver` |
| **分析** | LangGraph collect/inspect/trace/synthesize 子图；真实能力目录与工作流目录 |
| **可观测** | 进程共享 Tracer、可选 Postgres trace store、W3C traceparent、官方 Prometheus、可选 OTel |
| **异步** | 有界线程池、持久任务状态、租户隔离轮询/SSE、前端异步轮询 |
| **测试** | pytest + Ruff + mypy；真实 PG 用例在 CI 执行 |
| **CI** | GitHub Actions，Python 3.12/3.13 质量/测试矩阵、Docker 镜像构建、`contents: read` |

## 架构

```
Client / curl / OpenAPI UI
        │
        ▼
FastAPI gateway — apps/api/main.py :8762
  /health · /ready · /metrics · /chat · /chat/async · /tasks · /knowledge · /workflows
        │
        ▼
LangGraph StateGraph — plan → execute → 条件路由
  AgentTask 状态机 · token/cost · 状态历史
        │
        ├── Tools   → 内置运维 / SCM REST（默认 mock）/ MCP（可选）
        ├── Context → 预算/压缩 → memory providers → episodic recall
        ├── RAG     → hashing embedding → 向量索引 → rerank → pgvector?
        ├── Policy  → allow / need_approval / deny → approval + paused stores
        └── Workflow→ durable guards → 可选 PostgresSaver checkpoint
        │
        ▼
Observability — 内存 Tracer → Prometheus? / OpenTelemetry?
```

本仓库没有跨进程 RPC、服务注册中心或消息队列。LangGraph、LangChain Core、Tenacity 与 Prometheus client 是必需的进程内依赖；可选外部依赖只有 Postgres、SCM、MCP 与 OpenTelemetry，全部由显式环境变量或可选包开启。

## 覆盖场景

每个场景都由下列代码实现，并用 fixture 或默认 mock 路径测试。右列写的是真实约束，不是宣传语。

| 场景 | Agent 做什么 | 约束 |
| --- | --- | --- |
| **IT 运维** | 接收故障问题，尝试已配置的 metrics/logs/git 数据源，查知识库，并可拉取真实 SCM 订单 | `run_it_ops`；不可用数据源写入 trace，绝不编造观测 |
| **合同合规** | 读取 contract dict/JSON，校验必填字段，标记风险条款与金额阈值，检索制度，并在有 supplier id 时调用供应商工具 | `review_contract`；缺数据返回 `insufficient_data`，不编造结果 |
| **销售分析** | 读取 `workflow/data/sales_week.json`，计算 GMV / 订单 / 客单价 / 支付失败 / 类目变化，再补 metrics 与知识库调用 | `analyze_sales`；缺文件或空数据返回 `insufficient_data` |

> [!NOTE]
> 三个场景是演示流程，不是生产 BI 或合同系统连接器。只有配置 `SCM_GATEWAY_URL` 才会使用真实 SCM 数据；否则报告会明确标记数据源不可用。

## 包结构

| 包 | 职责 |
| --- | --- |
| `apps/api` | FastAPI 网关、`/chat`、`/approval`、`/resume`、`/metrics`、启动接线 |
| `agent/runtime` | LangGraph `StateGraph` 运行时、`AgentState`、`AgentTask`、挂起任务持久化 |
| `agent/tools` | Tool Registry、guarded executor、内置运维工具 |
| `agent/mcp` | 可选 MCP server 与纯函数 spec/call helper |
| `agent/context` | 预算上下文组装、压缩、memory provider |
| `agent/memory` | 五层 `MemoryStore` 与 `EpisodicMemoryStore` |
| `knowledge` | 文档、切分、hashing embedding、向量索引、rerank、pgvector 可选 |
| `security` | `PolicyEngine`、`ApprovalStore`、InMemory/Postgres repository |
| `workflow` | 原生 LangGraph 报销工作流、Tenacity 重试、checkpoint 生命周期、场景与 fixture |
| `analysis` | 只读系统/工作流目录、trace 解释、LangGraph 分析子图 |
| `observability` | 内存 Tracer、Prometheus metrics、OTel 适配 |
| `infrastructure/pg` | connector 抽象、Postgres/InMemory 实现、DDL |
| `evaluation` | 基于用例的 evaluator |
| `scripts/db` | `db_agent` 的 `agent_schema.sql` |
| `tests` | 离线测试 + opt-in Postgres/pgvector 集成测试 |

### 目录结构

```
cognora-enterprise-agent/
├── apps/api/                # FastAPI 网关
├── agent/
│   ├── runtime/             # loop · state · agent_task · paused_tasks
│   ├── tools/               # registry · executor · builtin tools
│   ├── mcp/                 # 可选 MCP server
│   ├── context/             # assembler、budget、compression、memory providers
│   └── memory/              # store + episodic
├── knowledge/               # embedding · vector_index · store · pgvector
├── security/                # policy · approvals
├── workflow/                # graph · checkpoint · scenarios · data/
├── observability/           # tracing · metrics · otel
├── infrastructure/pg/       # connector · schema
├── evaluation/              # evaluator
├── scripts/db/              # agent_schema.sql
├── tests/                   # 离线 + opt-in 集成测试
└── docs/superpowers/        # 设计规格与实现计划
```

## 关键架构模式

### 持久化 HITL 与精确匹配审批

写操作不能因为用户“说了”就执行。`PolicyEngine` 对读返回 `allow`，对写返回 `need_approval`，对未知或跨租户操作返回 `deny`。状态机先原子 claim（`approved` + 未消费 → `in_progress`，带租约），再执行，成功才置 `done` + `consumed`，失败置 `failed` 并记录脱敏摘要；特权 executor 只在审批单处于 `approved`/`in_progress`、未被消费、且存储的 `tool` + `args` 与待执行动作完全匹配时才放行。`POST /approval/{id}/decide` 记录决策；`POST /chat/{task_id}/resume` 执行这一个已批准动作，被驳回则取消任务。

配置 `AGENT_PG_DSN` 后，审批单落 `agent_approval`，完整 `AgentState` 快照（含 `AgentTask`）落 `agent_paused_task`，按 `(tenant_id, task_id)` 隔离。没有 DSN 时只在进程内；重启会丢失挂起审批，但离线测试永远不需要数据库。

resume 是 claim-first：原子条件 `UPDATE ... WHERE status='approved' AND consumed=FALSE` 把行置为 `in_progress`，同时写入租约和**新的 `claim_token UUID`**，只有胜者执行。续期、`complete`、`fail` 全部带 `AND claim_token = $token`：丢失租约的旧执行者影响 **0 行**、不写任何终态，返回 **409 `approval lease lost`**，绝不会覆盖新持有者的行。执行期心跳每 `租约/3` 续一次 `lease_until`，所以**租约不再需要大于最大工具时长**。续期同样是条件更新（`status='in_progress' AND lease_until > now()`），已被回收的行不会被续命；续期 0 行（或数据库连续失败超过阈值）即停止心跳，resume 返回 **409 lease lost** 而不是伪造的 `done`。启动时校验余量：`max_failures * interval` 必须 `< 租约`，不满足直接失败（fail-fast，不静默降级）。工具超过 `AGENT_TOOL_TIMEOUT_SECONDS` 后放弃等待，审批置 `failed`、`last_error` 固定为 `tool timeout`，心跳随 `finally` 停止——卡死的工具不会因为心跳续命而永远停在 `in_progress`。首次 `/chat` 的工具调用也受同一超时约束，超时返回 `status=failed`、`reply=tool_timeout`，不会无限阻塞。进程被 SIGKILL 时心跳随进程消失 → 租约自然过期 → 下一次 resume 回收。

写工具幂等落在 `agent_tool_effect`，唯一键 `(tenant_id, approval_id, tool_name, args_hash)`。工具执行前，resume 用 `INSERT ... ON CONFLICT DO NOTHING` 占位（`status=started`），只有占位成功者才真正调用工具。之后同一 approval + 同一工具 + 同一参数的尝试：看到 `succeeded` 就直接回放存储的结果引用（`sha256:` 摘要，绝不含原始载荷）而**不再执行**；看到 `started` 返回 **409 `tool execution already started`**（不并跑）；看到 `failed` 时，只有 `maybe_side_effect=false` 才允许一次重试（`attempt=2`）。干净失败会把审批释放回 `approved`，修复工具或策略后可重试同一动作。结果不明确时返回 **409 `manual reconciliation required`**，审批置 `failed`，绝不自动重放。`args_hash` 是稳定序列化：递归键排序、剔除 `tenant_id`/请求与追踪 ID/时间戳等易变字段、紧凑 JSON、sha256。超时会把 effect 记为 `failed` 且带 `maybe_side_effect=true`，调用方能区分「不确定是否已生效」与「干净失败」。

若崩溃发生在「占位 `started` → 写回结果」之间，effect 会停在 `started`。惰性回收会处理这类行：`started` 超过 `AGENT_TOOL_EFFECT_STALE_SECONDS` 后置为 `failed`、`maybe_side_effect=TRUE`，并写入固定 `last_error` `stale started effect reclaimed`。由于结果不明确，此后必须人工对账，不会重新进入自动重试预算。回收条件必须**同时满足**：`status='started'`、`updated_at` 早于 stale 窗口、对应 approval 已不再活跃（`status <> 'in_progress'` 或 `lease_until <= now()`，或审批行已不存在）。**只要 approval 仍持有活跃租约，就绝不回收**。回收随进程启动和每轮 resume 的 `reclaim_expired_claims()` 一起执行，不新增长驻线程；重复执行幂等（条件更新第二次 0 行）。`tool_effect_reclaimed_total` 统计回收行数。

运维侧用 `scripts/ops/stuck_tool_effects.py` 提供只读视图，同时列出 stale `started` 与需要人工对账的不确定 `failed` effect（tenant、approval、tool、`args_hash` 前 8 位、status、attempt、`maybe_side_effect`、脱敏 `last_error`、时间戳，以及对应 approval 的 status/lease）。选择维护脚本而非 admin 接口：不新增网络面与鉴权面，应用起不来时也能直接连库排查，且绝不打印明文参数或结果。

已知限制：
- 已覆盖场景的重放上界：**同一 approval + 同一工具 + 同一参数**下，结果已写回（`succeeded`）时崩溃/重试的 resume 执行写操作 **0 次**（回放 effect 行）。若崩溃发生在结果写回之前，stale 回收会置 `failed(maybe_side_effect=true)` 并拒绝自动重放，转为人工对账。这不是「任意场景零重放」：不同参数视为不同 effect，非本框架发起的工具调用不受保护，超时后被放弃的线程里工具仍可能继续跑完。
- 多实例：`claimed_by`（来自 `AGENT_INSTANCE_ID`，缺省 `hostname:pid`）由 claim 写入、续期校验；惰性回收会跳过本实例**自己的未过期**租约。他实例真正过期的租约仍会被回收——这是预期的崩溃恢复，不是缺陷。`claimed_by` **不提供**跨主机 fencing 或 exactly-once 副作用：两个进程共用同一 `AGENT_INSTANCE_ID`、宿主机暂停、或工具已经产生副作用的情况仍不受保护。多实例部署应给每个实例不同 ID，并把这里理解为 at-most-once **尝试**，而不是分布式锁。
- 墙钟测试：心跳/回收用例（`tests/test_approval_heartbeat.py`、`test_approval_concurrency.py`）依赖真实时间（sleep、租约快进）。它们是回归保护，**不是逻辑不变量**，CI 机器负载高时可能抖动。
- `execute_with_timeout` 在子线程里执行工具且无法强杀：超时后那个被放弃的线程仍可能在后台跑完。effect 行会记 `maybe_side_effect=true`，但该标志是信息，不是回滚。
- stale 回收是判断而非证明：一个确实很慢但仍在跑、且审批租约已过期的工具，与崩溃遗留无法区分。调小 `AGENT_TOOL_EFFECT_STALE_SECONDS` 会更快解锁，也会更早误判；默认取「工具超时 + 一个租约」正是为此。

### Episodic 记忆

每次 `AgentTask` 状态迁移都会追加到 `memory_episodic`。检索按任务类型、工具名与 2-gram/关键词重合度打分，排序前先按租户过滤。它刻意不依赖外部向量库；词面路径确定性强、可离线测试。

### 带硬过滤的检索

`KnowledgeService` 在检索前按认证角色派生权限：employee 只看 employee，manager 看 employee+manager，finance 看 employee+finance，admin 看全部。默认 embedding 是本地 feature hashing，`pip install -e .` 不下载模型。`RAG_PGVECTOR_ENABLED=1` 启用严格 pgvector：DSN、扩展或查询失败会直接报错，不会静默返回种子/mock 内容。文档摄入按版本幂等，管理接口受内部签名与角色保护。

真实 pgvector 实例已验证：`192.168.0.121:5434/db_agent_vector`，扩展 `vector 0.8.7`。`tests/test_rag.py` 在该库 **7/7 通过**，向量命中测试首先返回运维文档。不要复用 **5433**，它被另一个项目占用。主持久化库仍是 `192.168.0.121:5432/db_agent`，它没有 `vector` 扩展，因此那里的 pgvector 测试按设计 skip。

### 原生 LangGraph 工作流

`agent/runtime/loop.py` 始终构建真正的 LangGraph `StateGraph`；`plan` 与 `execute` 是图节点，条件边负责完成、HITL 挂起、失败与迭代上限。报销工作流同样是单一原生 `StateGraph`（`fetch → check → policy → judge`），节点内使用 Tenacity 重试；`ToolTimeout` 因工作线程无法强杀而绝不自动重试。持久化模式使用 LangGraph `interrupt` 与 `Command(resume=...)`；resume 校验 checkpoint 中的具体 expense 与审批绑定，再原子 claim 并消费审批。MemorySaver 是离线默认，PostgresSaver 将 checkpoint 落到 `db_agent`；显式 Postgres DSN 失败直接报错。`/workflow/expense/execute` 与 `/workflow/expense/{thread_id}/resume` 提供受租户/角色/审批约束的执行入口；`workflow/graph_lang.py` 仅保留兼容导入。

### 只读系统与工作流分析

Planner 可以选择六个 typed 工具：`system.describe`、`system.analyze`、
`workflow.list`、`workflow.get`、`workflow.analyze` 与 `trace.explain`。
`system.analyze` 运行真实 LangGraph 子图（`collect → inspect_workflows →
explain_trace → synthesize`），输入来自实时 StructuredTool 目录、编译后的报销图和租户内 trace。报告包含证据、风险等级与建议，绝不执行工作流或修改状态。trace 携带 `tenant_id`，跨请求 Tracer 共享存储并限制保留数量；输出前统一脱敏并限制大小。配置 `AGENT_PG_DSN` 后，完成的 trace 写入 `agent_trace`，支持跨副本解释；未配置时仅在当前进程可用。SCM 出站请求携带 W3C `traceparent`；缺失或跨租户 trace 返回 `trace_not_found`。

### MCP 只支持 stdio，刻意不做常驻服务

`python -m agent.mcp.server` 以 stdio 启动 MCP server。它刻意**不是**常驻 HTTP 服务：MCP 客户端把进程作为子进程拉起，通过 stdin/stdout 通信，因此没有端口、没有 daemon，也没有后台服务需要部署。若要改成长生命周期 HTTP 形态，需要另行设计会话、认证与生命周期；当前发布不声称已经部署常驻 MCP 服务。

### 不绑定厂商的可观测性

内存 `Tracer` 始终记录任务生命周期。必需的官方 `prometheus-client` registry 直接渲染 `GET /metrics` 的任务状态、工具调用与 trace 事件计数。安装 `opentelemetry-*` 与 `opentelemetry-exporter-otlp` **且** 配置 `OTEL_EXPORTER_OTLP_ENDPOINT` 后，同一批事件通过真实 `SimpleSpanProcessor` / OTLP exporter 写 span（gRPC 4317 或 HTTP 4318；`_protocol_for` 按端口选择）。适配器直接进入/退出 `start_as_current_span` 上下文；缺 OTel 包或 endpoint 绝不影响启动。endpoint 不是密钥，但日志里不会出现 DSN/密码。

验证 collector 接受了 OTLP metrics：`curl http://192.168.0.121:8889/metrics` 暴露 `agent_verify_points_total{result="ok"} 3`（HTTP）与 `agent_verify_grpc_points_total{result="ok"} 7`（gRPC）。该 collector 只是本地 HTTP/gRPC receiver + Prometheus exporter + debug 输出，没有外部后端、保留或告警，不声称是生产部署。

## 运维

### 持久化

`AGENT_PG_DSN` 是审批、挂起任务、Episodic 记忆与 checkpoint 的唯一开关。建独立库并执行幂等 schema：

```bash
psql "postgresql://<user>:<password>@192.168.0.121:5432/postgres" \
     -c "CREATE DATABASE db_agent OWNER <user>;"

export AGENT_PG_DSN="postgresql://<user>:<password>@192.168.0.121:5432/db_agent"
psql "$AGENT_PG_DSN" -f scripts/db/agent_schema.sql
```

如果本机没有 `psql`，可以用任意 Postgres 客户端（例如 `psycopg`）执行同一份 DDL。脚本会创建 `agent_approval`、`agent_paused_task` 与全部 `memory_*` 表。LangGraph 的 `PostgresSaver.setup()` 首次使用时创建 `checkpoints` / `checkpoint_*`。

### CI 与发布

`.github/workflows/ci.yml` 在 Python **3.12 / 3.13** 上执行 Ruff、mypy 和 Docker 镜像构建；测试任务启动一次性 Postgres service、初始化 `scripts/db/agent_schema.sql`，再带 `AGENT_TEST_PG_DSN` 执行 `pytest -q -rs`。并发与 kill/restart 演练若 skip 会直接失败。`DEEPSEEK_API_KEY` 与 `SCM_GATEWAY_URL` 保持未配置，因此真实模型/网关路径和 pgvector 探测仍按设计 skip。

`master` 已启用 branch protection：要求 PR、禁止强推、禁止删除分支，不强制 review 数。`v0.6.0` 是附注 tag，Release 从 tag 创建。

### 测试

```bash
# 裸装（无可选依赖、无 DSN）
pip install -e . && pytest -q
# Python 3.13：498 passed, 31 skipped

# 可选依赖，仍无 DSN
pip install -e ".[mcp,observability,langgraph]" && pytest -q

# 真实 Postgres 集成（db_agent；无 vector 扩展）
export AGENT_TEST_PG_DSN="postgresql://<user>:<password>@192.168.0.121:5432/db_agent"
pytest -q

# 真实 pgvector 集成（db_agent_vector；vector 0.8.7）
export AGENT_TEST_PG_DSN="postgresql://<user>:<password>@192.168.0.121:5434/db_agent_vector"
pytest -q
```

可选依赖与真实数据库命令是验证入口，通过/跳过数量取决于已安装 extras 和目标数据库。v0.5.9 的人工 pgvector 验证曾全套通过，`tests/test_rag.py` 为 **7 passed, 0 skipped**，但这不等于 CI 保证。

## FAQ

<details>
<summary><strong>不配 Postgres 或模型 key 能跑吗？</strong></summary>

能。没有 `AGENT_PG_DSN` 时审批与挂起任务在进程内存，Episodic 记忆是进程内列表。没有 `DEEPSEEK_API_KEY` 时 planner 退回 `echo`，未配置工具明确返回不可用而非假数据。`pip install -e . && pytest -q` 就是预期离线路径。

</details>

<details>
<summary><strong><code>GET /metrics</code> 需要额外安装包吗？</strong></summary>

不需要。`prometheus-client` 是必需依赖，`/metrics` 直接由官方 `CollectorRegistry` 渲染。`observability` extra 只增加 OpenTelemetry SDK 与 OTLP exporter。

</details>

<details>
<summary><strong>实际运行的是哪一套图实现？</strong></summary>

Agent runtime 与报销工作流都使用原生 LangGraph 图，没有模拟分支。MemorySaver 是离线默认；安装 `pip install -e ".[langgraph]"` 并配置 `AGENT_PG_DSN` 后，PostgresSaver 提供持久化工作流 checkpoint。

</details>

<details>
<summary><strong>为什么 Postgres 测试被 skip？</strong></summary>

它们由 `AGENT_TEST_PG_DSN` 门控。指向可达的 `db_agent` 后运行 `pytest -q`；pgvector 测试还要求 `vector` 扩展。应用本身不读取 `AGENT_TEST_PG_DSN`。

</details>

<details>
<summary><strong>为什么 SCM 或运维工具返回不可用？</strong></summary>

对应数据源尚未配置。设置 `SCM_GATEWAY_URL` 与委托认证后可调用真实 SCM；metrics/logs/git/db fixture 只有显式设置 `AGENT_ENABLE_MOCK_TOOLS=1` 才开启。

</details>

## 文档

- [AGENTS.md](./AGENTS.md) — 仓库工作说明、架构不变量、构建/测试命令
- [CHANGELOG.md](./CHANGELOG.md) — 版本历史与激活条件
- [CONTRIBUTING.md](./CONTRIBUTING.md) — 离线测试规则、可选依赖策略、PR 流程
- [docs/superpowers/plans/2026-09-15-enterprise-agent-roadmap.md](./docs/superpowers/plans/2026-09-15-enterprise-agent-roadmap.md) — 阶段路线图
- [docs/superpowers/plans/2026-09-16-v0.5.0-roadmap.md](./docs/superpowers/plans/2026-09-16-v0.5.0-roadmap.md) — 后续候选
- [SECURITY.md](./SECURITY.md) — 漏洞报告
- [CODE_OF_CONDUCT.md](./CODE_OF_CONDUCT.md) — 社区约定

漏洞请通过 [SECURITY.md](./SECURITY.md) 报告。

## 相关项目

- **[cognora-aura-platform](https://github.com/dengxingzhi000/cognora-aura-platform)** — 本 Agent 在配置 `SCM_GATEWAY_URL` 后可调用的 Java/Spring Cloud 供应链平台。
- **[enterprise-agent](https://github.com/dengxingzhi000/enterprise-agent)** — 本 Agent 早期历史的原始仓库。

## 贡献

欢迎参与！可以在 [Issues](https://github.com/dengxingzhi000/cognora-enterprise-agent/issues)
报告 bug 或提功能建议，也可以直接发 PR。

请先读 [CONTRIBUTING.md](./CONTRIBUTING.md)，其中包含离线优先测试规则、可选依赖策略与 CI 检查项。

1. Fork 仓库
2. 创建分支（`git checkout -b feature/amazing-feature`）
3. 提交（`git commit -m 'feat: add amazing feature'`）
4. 推送（`git push origin feature/amazing-feature`）
5. 发起 Pull Request

所有重要变更记录在 [CHANGELOG.md](./CHANGELOG.md)。参与者需遵守 [CODE_OF_CONDUCT.md](./CODE_OF_CONDUCT.md)。

## License

[Apache License 2.0](./LICENSE)

---

<div align="center">

**为可运维的企业 AI Agent 而写，离线路径真的能跑。**

</div>
