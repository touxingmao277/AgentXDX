# 开发与架构

[返回首页](../README.md) · [验证方法](#测试覆盖) · [Agent 流程](#agent-协作流程) · [系统架构](#系统架构)

## 本地开发与验证

本机开发时，先启动数据库和 Redis。等待数据库健康检查通过，再运行迁移。

```powershell
uv sync --frozen --extra dev
docker compose up -d --wait postgres redis
uv run alembic upgrade head
```

将 `.env` 中的 `MCP_SERVER_URL` 设为 `http://127.0.0.1:8001/mcp`。在三个终端分别启动 API、MCP 工具服务和 worker。

```powershell
uv run uvicorn backend.app.main:app --reload
uv run python -m backend.mcp_server.server
uv run python -m backend.app.workers.run
```

本机 API 可通过 [Swagger UI](http://127.0.0.1:8000/docs) 测试。仓库内的 Nginx 配置将 `/api/` 代理到 Compose 网络中的 `api:8000`。使用网页工作台时建议按[快速启动](../README.md#快速启动)启动整套服务，避免本机进程与容器同时占用端口。

## 测试覆盖

在项目根目录运行以下命令，可用模拟用量验证聊天计费档位、缓存计价、文档证据定位和两套评测的评分规则。命令仅运行本地测试，不会启动真实评测。

```powershell
$env:AGENTD_EVAL_INTEGRATION = '0'
uv run python -m pytest -q backend/tests/test_evaluations.py backend/tests/test_knowledge.py
```

### 完整回归

完整套件会读写数据库和 Redis。请在独立的测试终端将 `DATABASE_URL`、`REDIS_URL` 指向专用测试服务。确认连接地址后再迁移和运行测试。外部模型和搜索使用模拟服务。前端语法检查需要 Node.js。

```powershell
uv run alembic upgrade head
$env:AGENTD_EVAL_INTEGRATION = '1'
uv run python -m pytest -q
uv run ruff check backend evals
uv run ruff format --check backend evals
node --check frontend/main.js
node --check frontend/documents.js
```

- [研究评测测试](../backend/tests/test_evaluations.py)使用 ARQ、Redis 和 PostgreSQL，模拟 30 题 Live 和 Replay。测试结果写入 pytest 临时目录，数据库记录保留在测试库的 `agentd_eval` 中。
- [知识库测试](../backend/tests/test_knowledge.py)检查独立模型配置、63 处证据定位、四种策略、基线差值、文档上传重试、会话隔离和删除后的引用快照。
- [完整研究流程测试](../backend/tests/test_full_workflow.py)在完整测试套件中验证报告生成、三种格式导出、同一会话创建新版本和删除会话。

## 技术栈与设计思路

| 技术 | 在项目中的用途 | 选择原因 |
| --- | --- | --- |
| Python、FastAPI | 提供异步 HTTP API、会话/任务/报告接口和 WebSocket | 支持异步调用和实时事件推送 |
| LangChain Core 与 langchain-openai | 连接兼容 OpenAI API 的聊天模型、结构化输出和嵌入模型 | 将模型调用封装为可配置的组件，便于替换服务商 |
| LangGraph | 编排研究、分析、产品建议、质疑和返工节点 | 工作流有明确状态、分支和检查点，可单独追踪阶段进度并从检查点恢复 |
| MCP | 通过协议连接研究工具。Tavily 被封装为 `search_web` 工具 | 将 Agent 的决策与工具服务实现分离，工具可独立发现和测试 |
| Tavily API | 搜索公开网页并返回来源摘录 | 为竞品研究提供外部资料入口，并保留链接供人工核对 |
| ARQ、Redis | ARQ/Redis 承载独立后台任务队列和有限重试。Redis Pub/Sub 发布任务进度事件 | 长时间模型/搜索任务不占用 HTTP 请求。临时故障可延迟重试，实时事件可推送到浏览器 |
| PostgreSQL、SQLAlchemy、Alembic | 持久化会话、消息、任务、事件、来源和报告，并管理迁移 | 以关系数据保存可查询的业务状态和历史 |
| pgvector | 保存及检索会话语义记忆和文档向量 | 为后续追问提供相关历史片段，同时保留会话作用域和来源引用 |
| Docker、Docker Compose | 启动本地依赖与服务。沙箱示例使用受限容器执行固定文本统计 | 让开发环境可重复，并展示最小权限、无网络和资源上限等隔离实践 |
| 原生 HTML、CSS、JavaScript、Nginx | 提供响应式工作台，并将 `/api` 代理至后端 | 保持首版前端轻量，减少构建链路，页面可直接由 Nginx 提供 |
| pypdf、python-docx、jieba | 解析正文、按结构切分、中文分词 | 保留原文定位，用 PostgreSQL 全文索引检索关键词 |
| ReportLab、python-docx | 从 Markdown 报告生成 PDF 和 DOCX | 让同一份报告内容可供网页阅读和文件分发 |

聊天、嵌入和重排各自使用独立的服务地址、API 密钥和模型名，可以分别接入不同的服务商。嵌入模型须支持 1024 维输出。详见[检索配置](retrieval.md#检索配置)。

## Agent 协作流程

```mermaid
flowchart LR
    U[用户消息] -->|发送| I[意图路由]
    I -->|普通聊天或仅联网模式下的追问| Chat[结合会话直接回复]
    U -->|直接问资料| QA[检索勾选文档并引用摘录回答]
    I -->|资料追问| QA
    I -->|需要澄清| Chat
    I -->|竞品调研| R[研究 Agent]
    R -->|范围包含联网| T[MCP / Tavily 搜索]
    R -->|范围包含文档| K[会话资料混合检索与可选重排]
    T --> E[整理证据并分配来源编号]
    K --> E
    E --> A[分析 Agent]
    A --> P[产品 Agent]
    P --> C[质疑 Agent]
    C -->|补充资料| R
    C -->|修改分析| A
    C -->|修改方案| P
    C -->|无需返工或达到上限| D[结构化报告与来源]
    D --> W[网页、复制与文件导出]
    W -->|可修改市场和研究重点后重做| R
```

1. **研究 Agent** 先广泛检索，再按候选竞品分别定向搜索，整理可追溯来源。搜索摘要是线索，不能自动视为已经核实的完整事实。
2. **分析 Agent** 比较竞品的目标用户、核心功能和差异。证据不充分时把缺口写入结果。
3. **产品 Agent** 基于输入和对比提出目标用户、核心场景及 MVP 功能，并把未验证的业务前提列为假设。
4. **质疑 Agent** 检查事实是否引用来源、识别冲突与无依据断言，并给出修正目标：补充资料、修改分析、修改方案或无需返工。需要访谈的假设及无法解决的资料缺口直接写入报告。一次研究最多自动返工一次。补充资料会从研究节点继续，分析和方案修改则从对应节点继续。
5. **报告生成** 将竞品、分析、建议、假设、限制和来源合并为结构化内容及 Markdown。

LangGraph 状态显式保存任务输入、来源、竞品、分析、方案、审核意见和返工次数。每个角色使用结构化输出模型，减少后续节点依赖自由文本猜测字段。

### 两阶段搜索与定向补搜

联网研究、联合研究、Live 和固定资料采集共享 [网页检索逻辑](../backend/app/orchestration/web_search.py)。仅使用会话资料时跳过网页搜索和竞品发现。

1. 首次搜索最多取 8 条网页。研究 Agent 增加一次结构化调用，从标题和摘录中选出最多 3 个有依据的竞品，提出候选官方域名和待核实的问题。
2. 每个候选竞品并发查询一次，最多取 4 条。有效的候选域名通过 [Tavily 搜索接口](https://docs.tavily.com/documentation/api-reference/endpoint/search) 的 `include_domains` 限定，补搜使用 `prefer` 保留站外结果。域名缺失或无效时直接广搜。首轮合并发现池中的相关证据，限定搜索无结果时也能复用。清单逐题保存 `queries` 与对应的 `search_filters`。
3. 质疑 Agent 如需补搜，返回最多 3 组竞品名和具体问题。Live 并发查询，Replay 只匹配本地补充证据。已有 S、D 编号不变，新增证据去重后追加。分析或产品建议返工不重新搜索。

网页证据记录来源主体 `origin`、页面类型 `page_type` 和产品归属 `subject`。A 级用于候选厂商站点上的产品、定价、帮助文档和操作指南，B 级用于可识别的媒体、机构或厂商白皮书，C 级包含营销文章、工具目录、测评和博客，D 级为社区讨论，其余为 `unknown`。域名由模型提出，分级仅是启发式判断，无法证明官方身份或结论属实。

系统剔除公司动态、无关推荐和明显错配的产品页，横评尽量只截取对应小节。清理追踪参数，合并重复网址和相似摘录。按等级和主题相关性排序，同级优先覆盖不同站点，各竞品轮流进入证据池。搜索工具每条最多接收 16000 字符，按研究重点或该产品的补搜问题选取连续片段。搜索服务本身可能只返回短摘录。

默认首轮最多 12 条、补充最多 9 条，每条网页正文最多 1000 字符。可分别配置 `WEB_RESEARCH_LIMIT`（1～12）、`WEB_REVISION_LIMIT`（1～9）和 `WEB_SNIPPET_CHARS`（200～2000）。调整只影响之后的联网研究与采集，已有固定资料不会被重写。报告中的联网搜索次数按应用发起的请求统计，失败重试也会计入。

点击 **发送** 时，聊天模型结合近期会话判断意图。普通交流直接回复，追问按当前资料范围处理，明确要求调研时创建研究任务，意图不清时请求澄清。点击 **直接问资料** 会跳过意图分类，直接检索勾选的文档。

## 系统架构

```mermaid
flowchart TD
    Browser[浏览器工作台] -->|HTTP / WebSocket| API[FastAPI]
    API --> Router[消息意图分类]
    Router -->|聊天 / 追问 / 澄清| Model[OpenAI 兼容模型]
    Router -->|研究请求| Queue[ARQ 任务队列]
    API -->|上传资料| Queue
    API -->|文档问答| Search[向量检索与关键词检索]
    Browser -->|取消研究| API
    Browser -->|状态检查| Status[轻量配置与服务检查]
    Status --> DB
    Status --> Redis
    API --> DB[(PostgreSQL + pgvector)]
    Queue --> Worker[独立 Worker]
    Worker -->|文档入库| Index[解析、切分、向量化与分词]
    Index --> DB
    Search --> DB
    Search --> Rank[RRF 融合与可选重排]
    Rank -->|问答证据| Model
    Graph -->|检索勾选文档| Search
    Rank -->|研究证据| Graph
    Worker -->|检查取消状态| DB
    Worker --> Graph[LangGraph 工作流]
    Graph --> Model
    Graph -->|范围包含联网| MCP[MCP 客户端]
    MCP --> Tavily[Tavily 搜索服务]
    Worker --> DB
    Worker --> Redis[(Redis 任务队列与 Pub/Sub)]
    API --> Redis
    API --> Export[报告导出]
```

接口层接收请求并快速返回任务 ID。ARQ worker 执行耗时的研究流程。任务和事件先写入 PostgreSQL，再发布 Redis 实时事件。浏览器通过 WebSocket 收到阶段更新。重连时可按事件序号从数据库补取。PostgreSQL 是会话、报告和事件的持久数据来源。Redis 用于后台任务队列和消息通知。任务取消、错误分类和运行状态检查都通过独立接口完成，避免把基础设施细节暴露给页面。

## 数据与上下文

- 每个会话保留原始消息和一份持续更新的摘要。普通聊天按约 6,000 Token 的预算选择近期消息，旧消息退出窗口时只增量更新摘要。已配置嵌入模型时，系统还会检索同一会话内相关的用户输入。
- 文档问答只用勾选范围内的片段作为证据。上一条用户问题帮助理解“它”“这款产品”等指代。回答没有有效的文档引用时，页面提示资料不足。
- 研究任务独立保存输入、事件、来源、结构化报告和 Markdown。删除整个会话会一并清理消息、摘要、语义记忆、文档、研究版本和检查点。请先取消或等待进行中的研究结束。

## Docker 沙箱边界

沙箱示例在独立容器中统计输入文本的字符数和行数，不执行网页脚本、用户提供的程序或任意 Shell 命令。容器关闭网络、使用非 root 用户、只读根文件系统、移除 Linux capabilities，并设置 CPU、内存、进程和运行时间限制。不挂载宿主目录或 Docker socket，也不向容器传递模型和 Tavily 密钥。

Tavily 搜索本身是外部 API 调用，不能据此称为“已在沙箱中运行”。容器隔离可以降低部分执行风险，但不等于绝对安全。
