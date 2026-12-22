# 竞品调研与产品方案助手

一个面向个人本地使用的多智能体产品研究工作台。输入一个产品想法，系统通过 Tavily 搜索公开资料，由研究、分析、产品和质疑四个 Agent 协作，整理竞品差异、MVP 建议和来源依据。页面实时展示任务进度，报告可在线阅读、复制或导出为 Markdown、PDF、Word。

这个项目同时用于学习和简历展示：它把多个 Agent 放进一条可追踪的异步工作流，并组合 MCP 工具接入、数据库持久化、WebSocket 事件、上下文管理和受限 Docker 执行示例。

## 项目背景

产品构想通常从一句话开始。要把它变成可讨论的方案，产品经理需要先找到同类产品、核对公开资料、比较用户和功能，再判断第一版应该解决什么问题。人工调研容易耗时，也容易把搜索摘要或未经验证的判断误当成事实。

本项目尝试把这段研究过程拆成职责清晰的步骤：先收集可追溯的公开资料，再基于证据比较竞品，由产品角色提出 MVP 建议，最后由质疑角色寻找证据缺口。系统将来源、分析和待验证假设放在同一份报告里，便于用户复核和继续讨论。

典型输入：

> 我想做一个面向小团队的任务管理工具，帮助团队分配任务并追踪进度。目标市场是中国。

系统的目标输出包括约三款竞品的概览与比较、目标用户和核心使用场景、第一版功能建议、待验证问题及来源链接。若公开资料不足，结果应说明证据缺口。

## 功能概览

- [命令行评测](#手动评测研究流程)使用固定的 30 个产品想法，支持真实联网和固定资料回放，记录事实引用、返工、耗时和模型开销。

- 通过网页新建、查看和删除历史会话；删除前确认，关联的对话、研究任务和报告等数据一并清理。
- 根据消息和近期上下文判断意图：普通聊天、已有报告追问、新研究任务或需要澄清的问题分别处理。
- 使用 Tavily 搜索公开资料，并记录标题、链接、摘录和获取时间。
- 由四个 Agent 按 LangGraph 流程协作；审核结果指定需要返工的环节，自动返工最多一次。
- 研究进行中可以取消任务；取消会记录状态，当前外部请求结束后不再执行后续 Agent 或搜索步骤。
- 失败任务会归类为模型配置、Tavily 搜索、PostgreSQL、Redis、超时或未知错误，并在网页显示对应的处理提示。
- 页面提供轻量运行状态卡，检查聊天模型、Tavily、嵌入模型、PostgreSQL 和 Redis 是否已配置或可连接。
- 同一会话可以按新的目标市场和研究重点重新发起研究；每个研究版本独立保存，旧报告不会被覆盖。
- 研究步骤完成后由 LangGraph 检查点保存进度；临时网络、超时、限流或服务端故障最多自动重试两次，最终失败后可从失败步骤继续；超过 20 分钟没有进度的任务会提示为可能中断，可手动接续。
- 通过 WebSocket 推送任务阶段和状态；事件保存在数据库，可按序号补取。
- 保存会话、消息、任务、来源、报告、摘要、语义记忆和 LangGraph 检查点。
- 支持上下文窗口预算、每个会话一份的持续摘要，以及配置嵌入模型后的 pgvector 语义检索。
- 在网页查看与复制报告，并导出 Markdown、PDF 和 Word。
- 提供一个受限 Docker 文本分析执行示例，演示对执行环境施加资源和权限边界。
- 日志记录任务 ID、会话 ID、阶段、状态、耗时和重试次数，便于定位任务卡住或失败的原因。

## 技术栈与设计思路

| 技术 | 在项目中的用途 | 选择原因 |
| --- | --- | --- |
| Python、FastAPI | 提供异步 HTTP API、会话/任务/报告接口和 WebSocket | 与 LangChain 生态兼容，适合用清晰的 API 边界组织服务 |
| LangChain | 连接兼容 OpenAI API 的聊天模型、结构化输出和嵌入模型 | 将模型调用封装为可配置的组件，便于替换服务商 |
| LangGraph | 编排研究、分析、产品建议、质疑和返工节点 | 工作流有明确状态、分支和检查点，比单次串行提示更容易观察与恢复 |
| MCP | 通过协议连接研究工具；Tavily 被封装为 `search_web` 工具 | 将 Agent 的决策与工具服务实现分离，工具可独立发现和测试 |
| Tavily API | 搜索公开网页并返回来源摘录 | 为竞品研究提供外部资料入口，并保留链接供人工核对 |
| ARQ、Redis | ARQ/Redis 承载独立后台任务队列和有限重试；Redis Pub/Sub 发布任务进度事件 | 长时间模型/搜索任务不占用 HTTP 请求；临时故障可延迟重试，实时事件可推送到浏览器 |
| PostgreSQL、SQLAlchemy、Alembic | 持久化会话、消息、任务、事件、来源和报告，并管理迁移 | 以关系数据保存可查询的业务状态和历史 |
| pgvector | 保存及检索会话语义记忆 | 为后续追问提供相关历史片段，同时保留会话作用域和来源引用 |
| Docker、Docker Compose | 启动本地依赖与服务；沙箱示例使用受限容器执行固定文本统计 | 让开发环境可重复，并展示最小权限、无网络和资源上限等隔离实践 |
| 原生 HTML、CSS、JavaScript、Nginx | 提供 Apple 风格的响应式工作台，并将 `/api` 代理至后端 | 保持首版前端轻量，减少构建链路，页面可直接由 Nginx 提供 |
| ReportLab、python-docx | 从 Markdown 报告生成 PDF 和 DOCX | 让同一份报告内容可供网页阅读和文件分发 |

聊天模型、嵌入模型、Tavily 密钥和服务地址通过环境配置，避免将凭据写入代码。聊天模型服务需兼容 OpenAI API；嵌入服务单独配置，向量列当前采用 1024 维。

## Agent 协作流程

```mermaid
flowchart LR
    U[用户消息] --> I[意图路由]
    I -->|普通聊天或报告追问| Chat[结合会话直接回复]
    I -->|需要澄清| Chat
    I -->|竞品调研| R[研究 Agent]
    R --> T[MCP / Tavily 搜索]
    T --> A[分析 Agent]
    A --> P[产品 Agent]
    P --> C[质疑 Agent]
    C -->|补充资料| R
    C -->|修改分析| A
    C -->|修改方案| P
    C -->|无需返工或达到上限| D[结构化报告与来源]
    D --> W[网页、复制与文件导出]
    W -->|可修改市场和研究重点后重做| R
    W -->|用户取消| X[任务标记为已取消]
    X -. 当前外部请求结束后检查 .-> R
```

1. **研究 Agent** 根据产品想法和目标市场搜索候选竞品，整理可追溯来源。搜索摘要是线索，不能自动视为已经核实的完整事实。
2. **分析 Agent** 比较竞品的目标用户、核心功能和差异；证据不充分时把缺口写入结果。
3. **产品 Agent** 基于输入和对比提出目标用户、核心场景及 MVP 功能，并把未验证的业务前提列为假设。
4. **质疑 Agent** 检查事实是否引用来源、识别冲突与无依据断言，并给出修正目标：补充资料、修改分析、修改方案或无需返工。需要访谈的假设及无法解决的资料缺口直接写入报告。一次研究最多自动返工一次；补充资料会从研究节点继续，分析和方案修改则从对应节点继续。
5. **报告生成** 将竞品、分析、建议、假设、限制和来源合并为结构化内容及 Markdown。

LangGraph 状态显式保存任务输入、来源、竞品、分析、方案、审核意见和返工次数。每个角色使用结构化输出模型，减少后续节点依赖自由文本猜测字段。

用户消息在进入研究流程前，先由聊天模型结合近期会话进行意图分类。普通交流直接回复；已有报告的追问结合会话历史回答；明确需要调研的消息创建研究任务；意图不清时请求用户澄清。分类是模型判断，用户可以用更具体的描述纠正系统理解。

## 系统架构

```mermaid
flowchart TD
    Browser[浏览器工作台] -->|HTTP / WebSocket| API[FastAPI]
    API --> Router[消息意图分类]
    Router -->|聊天 / 追问 / 澄清| Model[OpenAI 兼容模型]
    Router -->|研究请求| Queue[ARQ 任务队列]
    Browser -->|取消研究| API
    Browser -->|状态检查| Status[轻量配置与服务检查]
    Status --> DB
    Status --> Redis
    API --> DB[(PostgreSQL + pgvector)]
    Queue --> Worker[独立 Worker]
    Worker -->|检查取消状态| DB
    Worker --> Graph[LangGraph 工作流]
    Graph --> Model
    Graph --> MCP[MCP 客户端]
    MCP --> Tavily[Tavily 搜索服务]
    Worker --> DB
    Worker --> Redis[(Redis 热状态与 Pub/Sub)]
    API --> Redis
    API --> Export[报告导出]
```

接口层接收请求并快速返回任务 ID；ARQ worker 执行耗时的研究流程。任务和事件先写入 PostgreSQL，再发布 Redis 实时事件。浏览器通过 WebSocket 收到阶段更新；重连时可按事件序号从数据库补取。PostgreSQL 是会话、报告和事件的持久数据来源；Redis 用于后台任务队列和消息通知。任务取消、错误分类和运行状态检查都通过独立接口完成，避免把基础设施细节暴露给页面。

## 数据与上下文

- **会话与消息**：保存用户输入、Agent 报告和后续追问，支持页面恢复和删除历史会话。删除前需要确认；正在运行的研究需结束后才能删除，关联的任务、消息、报告、语义记忆和 LangGraph 检查点会一并清理。
- **任务与事件**：任务记录状态、当前阶段和错误；事件带单调递增序号，便于实时消费和断线补取。
- **来源与报告**：来源按任务保存，结构化报告和 Markdown 共用同一结果，导出内容保持一致。
- **上下文窗口**：按预算保留近期消息，为提示词和模型输出预留空间；当前使用近似 token 估算。
- **持续会话摘要**：每个会话只维护一份当前摘要。首次有旧消息退出上下文窗口时创建摘要；后续只把“上一份摘要 + 本次新退出窗口的消息”交给模型，生成新摘要并覆盖原摘要。已经处理过的旧消息不会被反复总结。
- **原始消息永久保留**：摘要只是帮助模型理解较早对话的补充，不会代替或删除原始聊天记录。最近还在上下文窗口内的消息始终以完整原文提供给模型。
- **语义记忆**：配置嵌入模型后，将会话内明确的用户信息写入 pgvector，并按会话作用域检索；重要事实仍需回查原始消息或来源。

每次处理普通交流或已有研究追问时，提供给模型的上下文由以下内容组成：

```text
当前会话摘要
+
需要时检索到的相关长期记忆
+
最近几轮完整原始对话
+
用户当前消息
```

原始聊天记录负责完整保存，近期消息负责保留细节，持续摘要负责承接已退出窗口的旧对话，语义记忆则在需要时按相关性找回可能有用的信息。如果本轮没有新的消息退出窗口，系统直接复用当前摘要，不额外请求模型生成摘要。

## Docker 沙箱边界

沙箱示例在独立容器中统计输入文本的字符数和行数，不执行网页脚本、用户提供的程序或任意 Shell 命令。容器关闭网络、使用非 root 用户、只读根文件系统、移除 Linux capabilities，并设置 CPU、内存、进程和运行时间限制；不挂载宿主目录或 Docker socket，也不向容器传递模型和 Tavily 密钥。

Tavily 搜索本身是外部 API 调用，不能据此称为“已在沙箱中运行”。容器隔离可以降低部分执行风险，但不等于绝对安全。

## 快速启动

### 环境要求

- Docker Desktop，使用 Linux 容器。
- 一个兼容 OpenAI API 的聊天模型服务。
- Tavily API Key。

### 1. 配置服务

```powershell
Copy-Item .env.example .env
```

编辑 `.env`，填写：

```dotenv
OPENAI_API_KEY=你的模型服务密钥
OPENAI_BASE_URL=https://兼容服务地址/v1
OPENAI_MODEL=模型名称
TAVILY_API_KEY=你的Tavily密钥
```

如果模型服务使用默认 OpenAI 地址，可以不填写 `OPENAI_BASE_URL`。如果启用语义记忆，还需配置嵌入模型名称，并设置 `EMBEDDING_DIMENSIONS=1024`；数据库向量列采用 1024 维。

### 2. 构建并启动

```powershell
docker compose up --build -d
```

Compose 会启动 PostgreSQL/pgvector、Redis、MCP 搜索服务、FastAPI、ARQ worker 和 Nginx 前端。API 容器启动时会执行 Alembic 数据库迁移。

### 3. 打开工作台

在浏览器访问 [http://127.0.0.1:5173](http://127.0.0.1:5173)，输入普通问题或产品调研想法。系统会判断消息意图；发起研究时可填写目标市场。历史会话可在页面选择恢复，也可确认后删除。API 文档可在 [http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs) 查看。

### 常用维护命令

```powershell
docker compose ps
docker compose logs --tail 100 api worker mcp
docker compose restart api worker mcp frontend
docker compose down
```

PostgreSQL 和 Redis 数据保存在 Compose 卷中。`docker compose down` 保留数据；删除卷会清除本地研究记录。

## 本地开发与验证

安装 Python 依赖并启动数据库和缓存：

```powershell
uv sync --extra dev
docker compose up -d postgres redis
uv run alembic upgrade head
```

分别在终端启动 API、MCP 工具服务和 worker：

```powershell
uv run uvicorn backend.app.main:app --reload
uv run python -m backend.mcp_server.server
uv run python -m backend.app.workers.run
```

本机运行时，将 `.env` 中 `MCP_SERVER_URL` 设为 `http://127.0.0.1:8001/mcp`；Docker Compose 会为容器设置内部服务地址。前端可以直接通过本地 Nginx 容器访问。

运行测试与代码检查：

```powershell
uv run python -m pytest -q
uv run ruff check backend evals
uv run ruff format --check backend evals
node --check frontend/main.js
```

## 手动评测研究流程

在项目根目录运行命令。修改代码、换模型、启动项目均不会触发评测。**Live 真实调用搜索服务和聊天模型，Replay 只复用搜索资料，仍会调用聊天模型。** 首次试用可以先选少量题。查询历史、比较已有报告和设定基线无需调用外部服务。

### 第一步　选择评测模式

| 你想做什么 | 使用方式 | 会产生哪些调用 |
| --- | --- | --- |
| 第一次采集资料，或检查完整研究流程 | `--mode live` | Tavily 搜索和聊天模型 |
| 对比模型或 Prompt 的改动，保持搜索资料相同 | `--mode replay` | 聊天模型，搜索结果从本地读取 |
| 查看历史、指定基线或比较两次已有结果 | `--list`、`--baseline`、`--compare` | 只读写本地文件 |

### 第二步　确认模型与价格

评测读取项目根目录 `.env` 的 `OPENAI_MODEL`，以完整模型名匹配 [evals/pricing.json](evals/pricing.json)。以下为阿里云百炼华北 2（北京）的实时推理公开价格，单位为人民币元 / 百万 Token。研究流程未开启深度思考，采用 [Qwen Plus 默认非思考模式](https://help.aliyun.com/zh/model-studio/deep-thinking/)。

| 模型与单次请求的输入量 | 普通输入 | 缓存命中输入 | 输出 |
| --- | ---: | ---: | ---: |
| [qwen-plus](https://help.aliyun.com/zh/model-studio/qwen-plus) · ≤ 128,000 | 0.8 | 0.16 | 2 |
| qwen-plus · 128,001～256,000 | 2.4 | 0.48 | 20 |
| qwen-plus · > 256,000 | 4.8 | 0.96 | 48 |
| [qwen3.7-text-embedding-flash](https://help.aliyun.com/zh/model-studio/qwen3-7-text-embedding-flash) | 0.125 | — | 不计输出 |

**每次模型调用独立选档。** 按[官方计价规则](https://help.aliyun.com/zh/model-studio/model-pricing)，128K 对应 128,000 Token。用本次总输入确定一档，按该档计算全部输入和输出，再把各次调用相加。一次输入 10,000、输出 2,000 Token 且无缓存命中时，估算费用为 `(10000 × 0.8 + 2000 × 2) ÷ 1000000 = 0.012 元`。

服务返回的缓存命中量按缓存单价计算，其余输入按普通单价计算。缺少缓存明细时全部输入按普通单价估算。当前研究评测不调用向量模型，向量单价仅作配置留存。报告不含 Tavily 费用、免费额度、活动优惠或额外折扣，实际扣费以服务商账单为准。

换模型时，在 `pricing.json` 增加与 `OPENAI_MODEL` 同名的条目，填写 `currency`、`input_per_million`、`output_per_million`。固定单价可省略 `tiers`，阶梯单价按 `above_input_tokens` 从小到大填写，严格超过该值才进入下一档。若改用其他地域或思考模式，需要同步调整单价。缺少单价时仍会记录 Token，缺价格或用量的费用显示为未知，已知部分单列。

### 第三步　试跑 3 题并检查结果

沿用上文的 `.env` 配置，宿主机需能访问 PostgreSQL、Redis 和模型服务，Live 还需配置 Tavily 并启动 MCP。命令行会把 Compose 默认的 `http://mcp:8001/mcp` 映射为宿主机的 `http://127.0.0.1:8001/mcp`。评测进程自带专用 Worker，不需要启动前端、API 或业务 Worker。

```powershell
docker compose up -d postgres redis mcp
uv run python -m evals.runner --help
uv run python -m evals.runner --mode live --limit 3
```

把下文的 `TRIAL_ID` 替换为刚才 3 题试跑的运行编号。先打开报告，查看成功题数、失败原因和模型费用。若前三题已有搜索资料，可以回放其中两题。尚未采齐默认资料时，回放需要显式选择资料编号。

```powershell
uv run python -m evals.runner --list
Get-Content -Encoding UTF8 evals/results/TRIAL_ID/report.md
uv run python -m evals.runner --mode replay --fixtures TRIAL_ID --cases case_001 case_003
```

### 第四步　执行全量评测并手动指定基线

下面的 `LIVE_ID` 和 `REPLAY_ID` 分别使用 30 题全量联网评测和全量回放评测的运行编号。3 题试跑不能设置为基线。

1. 运行 `uv run python -m evals.runner --mode live` 评测全部 30 题。默认串行，可添加 `--concurrency 2`，范围为 1 到 4。建议对照实验保持相同并发数。
2. 查看 `evals/results/运行编号/report.md` 和 `result.json`。前者列出指标、各 Agent 耗时和用量、失败题与退步项。后者保留逐题报告、来源摘录、调用记录、审核反馈、返工原因与配置版本。单题失败后继续，全部成功返回 0，存在失败返回 1。
3. 确认结果后，运行 `uv run python -m evals.runner --baseline LIVE_ID` 手动指定基线。只接受已结束且覆盖全部 30 题、至少有一份有效报告的运行。部分题可与基线中的同一批题比较。
4. 使用 `uv run python -m evals.runner --mode replay` 评测默认资料。首次采齐 30 题初始搜索结果的 Live 会成为默认资料版本，后续 Live 不覆盖。切换资料时显式添加 `--fixtures LIVE_ID`。完成后用 `--baseline REPLAY_ID` 单独设置回放基线。
5. 此后每轮自动对照启动时的匹配基线。不同模式、题集、评分版本、回放资料分别管理。旧结果与基线记录均保留。选择新的基线不改变之前的报告。

| 操作 | 命令 |
| --- | --- |
| 查看历史、当前基线和资料编号 | `uv run python -m evals.runner --list` |
| 继续中断的评测 | `uv run python -m evals.runner --resume RUN_ID` |
| 比较两次兼容的历史结果 | `uv run python -m evals.runner --compare OLD_ID NEW_ID` |

每完成一题都会原子保存结果。按 Ctrl+C 停止后，续跑会跳过已有结果的题目（包括已记录的失败题）。当时正在执行的题从头开始，之前未入档的调用可能已扣费。模型、提示词与输出结构、价格或资料变更后需另开一轮。历史对比要求旧结果覆盖新结果的题号，输出到新结果目录下的 `vs_旧编号.md`。

### 评测口径

V1 固定为 6 个行业，每个行业 5 题，简单、中等、困难各 10 题。启动时校验内容。仅把产品想法、目标市场与研究重点传给研究流程，`review` 中的核查提示和参考产品只供人工检查。回放按题号分别读取首次资料和返工补搜资料。缺首次资料时启动前提示，缺补搜时该题记录 `missing_revision_fixture`，不会调用搜索服务补齐。

| 指标 | 计算方式 |
| --- | --- |
| 任务成功率 | 已成功落库且必要内容有效的报告数 ÷ 已结束题数。仅有证据缺口的报告单列，最终质疑未通过也会单列 |
| 事实引用覆盖率 | 成功报告中有可追溯来源的事实数 ÷ 应引用事实总数。统计竞品概览、目标用户、功能、差异点和比较事实。同一竞品内相同文本去重，比较项单独去重。编号须对应有 HTTP(S) 地址和摘录的来源，证据内容是否支持结论由人工复核 |
| 质疑返工率 | 实际进入返工节点的题数 ÷ 完成首次质疑的题数。网络等故障的系统重试另计 |
| 平均耗时 | 成功题从创建会话、排队到读取落库报告的平均秒数，包含重试与返工时间。失败耗时单列 |
| 单题模型成本 | 所有题（含失败、重试、返工）的输入与输出 Token 分别乘以单价求和，再除以已结束题数。Tavily 及其他服务费用不计入模型成本 |

评测复用任务创建、ARQ、LangGraph 和 PostgreSQL 持久化逻辑，每题独立会话与队列。首次执行自动创建 `agentd_eval` schema，数据库用户需有创建权限。自动重试使用进程内检查点。评测不进入普通会话和 WebSocket，不包含前端、HTTP 传输和聊天意图识别。搜索快照、运行结果和基线只在本地保存，已从 Git 和 Docker 构建上下文排除。

## 项目结构

下面按用途列出项目中的源代码、配置、迁移、测试和前端资源。空的 `__init__.py` 文件用于标记 Python 包，便于 Python 按模块路径导入。

```text
.
├── .dockerignore                         # 构建 Docker 镜像时排除本地密钥、缓存和版本库文件
├── .env.example                         # 环境变量模板；复制为 .env 后填写本机模型与 Tavily 配置
├── .gitignore                        # 排除密钥、开发缓存、构建产物和本地规划文档，避免提交到 Git
├── Dockerfile                          # 构建 FastAPI、MCP 服务和 worker 共用的 Python 应用镜像
├── README.md                              # 项目背景、功能、技术选择、启动方法和代码导航
├── alembic.ini                            # Alembic 数据库迁移工具配置
├── compose.yaml                         # 编排 PostgreSQL、Redis、API、worker、MCP 和前端服务
├── pyproject.toml                         # Python 项目元数据、依赖组及 pytest/Ruff 配置
├── uv.lock                                # 锁定 Python 依赖版本，保证安装结果可复现
├── evals/
│   ├── datasets/research_v1.json           # 已冻结的 30 题和人工核查要点
│   ├── pricing.json                        # 模型计价配置
│   ├── runner.py                           # 手动执行、恢复、指定基线和历史比较
│   ├── execution.py                        # 独立队列、回放、模型用量与执行事件
│   ├── metrics.py                          # 逐题评分和批次统计
│   ├── storage.py                          # 版本校验、原子存档与基线管理
│   └── report.py                           # Markdown 报告和对比
├── backend/
│   ├── __init__.py                        # backend Python 包标记
│   ├── app/
│   │   ├── __init__.py                    # app Python 包标记
│   │   ├── config.py                      # 读取并校验模型、数据库、Redis、Tavily 等环境配置
│   │   ├── main.py                        # 创建 FastAPI 应用、注册接口和生命周期资源
│   │   ├── agents/
│   │   │   ├── __init__.py                # agents Python 包标记
│   │   │   └── schemas.py                 # 定义 Agent 结构化输出及消息意图数据模型
│   │   ├── api/
│   │   │   ├── __init__.py                # api Python 包标记
│   │   │   ├── conversation.py            # 接收消息、分类意图并创建聊天回复或研究任务
│   │   │   ├── reports.py                 # 查询研究报告及其来源信息
│   │   │   ├── sessions.py                # 列出、读取和删除会话及其关联数据
│   │   │   ├── tasks.py             # 创建、取消、重试任务，查询状态和事件并提供 WebSocket 实时流
│   │   │   └── system.py                  # 返回模型、Tavily、数据库和 Redis 的轻量状态
│   │   ├── application/
│   │   │   ├── __init__.py                # application Python 包标记
│   │   │   ├── events.py                  # 将任务事件持久化到 PostgreSQL 并发布 Redis 通知
│   │   │   ├── export.py                  # 将报告导出为 Markdown、PDF 和 DOCX
│   │   │   ├── retry.py                   # 判断任务故障是否适合自动重试并定义等待间隔
│   │   │   └── task_errors.py             # 将后台异常转换为稳定错误类别和用户提示
│   │   ├── domain/
│   │   │   ├── __init__.py                # domain Python 包标记
│   │   │   └── models.py                  # SQLAlchemy 会话、消息、任务、事件、报告与记忆实体
│   │   ├── infrastructure/
│   │   │   ├── __init__.py                # infrastructure Python 包标记
│   │   │   ├── database.py                # 创建数据库连接、会话工厂和 LangGraph 检查点存储
│   │   │   ├── redis.py                   # 创建 Redis 异步连接并管理应用生命周期
│   │   │   ├── sandbox.py                 # 在受限 Docker 容器中执行固定的文本统计示例
│   │   ├── memory/
│   │   │   ├── __init__.py                # memory Python 包标记
│   │   │   ├── context.py                 # 估算上下文预算、裁剪近期历史并组装模型上下文
│   │   │   ├── semantic.py                # 提取、写入并按会话检索 pgvector 语义记忆
│   │   │   └── summary.py                 # 每个会话维护一份当前摘要，只增量总结新退出窗口的消息
│   │   ├── orchestration/
│   │   │   ├── __init__.py                # orchestration Python 包标记
│   │   │   └── graph.py                   # 定义 LangGraph 状态、Agent 节点、审核路由和有限返工
│   │   └── workers/
│   │       ├── __init__.py                # workers Python 包标记
│   │       ├── research.py                # ARQ 后台研究任务入口及任务执行逻辑
│   │       └── run.py                     # 启动 ARQ worker 并注册任务函数
│   ├── mcp_server/
│   │   ├── __init__.py                    # mcp_server Python 包标记
│   │   └── server.py                      # MCP 服务入口，提供 Tavily 网页搜索工具
│   ├── migrations/
│   │   ├── env.py                         # 连接应用模型与 Alembic 迁移执行环境
│   │   ├── script.py.mako                 # 新建迁移文件时使用的 Alembic 模板
│   │   └── versions/
│   │       ├── 0001_initial.py             # 创建应用初始数据表和索引
│   │       ├── 0002_memory_vector_1024.py  # 将语义记忆向量列迁移为 1024 维
│   │       ├── 0003_single_current_summary.py # 每个会话只保留一份当前摘要并建立唯一约束
│   │       └── 0004_task_error_code.py        # 为任务保存可展示的错误类别
│   └── tests/
│       ├── test_context.py                 # 验证上下文预算、历史裁剪和摘要处理
│       ├── test_evaluations.py             # 验证题集、回放、用量计分、续跑和基线
│       ├── test_embeddings.py              # 验证嵌入维度配置与语义记忆兼容逻辑
│       ├── test_foundation.py               # 验证基础配置和基础组件
│       ├── test_full_workflow.py         # 模拟搜索和模型，验收会话、研究、报告、导出和删除全流程
│       ├── test_intent_routing.py           # 验证普通聊天、追问、研究和澄清的意图路由
│       ├── test_report_api.py               # 验证报告查询接口
│       ├── test_report_export.py            # 验证 Markdown、PDF、DOCX 报告导出
│       ├── test_research_graph.py            # 验证 LangGraph 研究协作及审核返工流程
│       ├── test_retry.py                    # 验证暂时故障分类、自动重试次数和手动重试保护
│       ├── test_session_deletion.py         # 验证会话删除及关联数据清理
│       ├── test_summary.py                  # 验证摘要创建、增量更新和无新消息时复用当前摘要
│       └── test_task_management.py          # 验证取消、错误分类和系统状态接口
└── frontend/
    ├── README.md                           # 前端本地访问说明及直接打开 HTML 的限制
    ├── index.html                          # 工作台页面结构和浏览器加载入口
    ├── main.js                             # 会话、消息、任务进度、报告展示及导出交互
    ├── nginx.conf                          # 提供静态页面并将 /api 请求代理到 FastAPI
    ├── styles.css                          # 工作台样式、响应式布局和思考/任务状态动画
    └── vendor/
        ├── dompurify-LICENSE.txt            # DOMPurify 第三方库许可文本
        ├── marked-LICENSE.md                # Marked 第三方库许可文本
        ├── marked.min.js                    # 浏览器端 Markdown 渲染库
        └── purify.min.js                    # 清理 Markdown 渲染结果中的不安全 HTML
```

`backend/migrations/versions/` 中的文件按编号记录数据库结构变化：`0001_initial.py` 创建最初的数据表和索引；`0002_memory_vector_1024.py` 将语义记忆向量列调整为 1024 维；`0003_single_current_summary.py` 清理同一会话多余的旧摘要，只保留最新一份，并建立唯一约束；`0004_task_error_code.py` 为任务增加错误类别列。服务启动时会自动应用尚未执行的迁移。

## 测试覆盖

评测模块默认使用本地模拟数据测试计分、续跑与基线。若要验证真实队列，先让 `DATABASE_URL` 和 `REDIS_URL` 指向独立测试服务，完成 Alembic 迁移，并在测试进程中设置 `AGENTD_EVAL_INTEGRATION=1`，运行 `uv run python -m pytest backend/tests/test_evaluations.py`。此测试对 30 题分别模拟 Live 和 Replay，使用真实 ARQ、Redis、PostgreSQL 和本地模型与搜索替身。测试资料输出到 pytest 临时目录，数据库记录留在测试库的 `agentd_eval` 中。

完整流程测试使用假的模型、搜索工具和任务队列，不会调用真实模型或 Tavily 服务，也不会产生外部费用。测试按以下顺序验证：创建会话 → 创建研究任务 → 模拟搜索和四个 Agent → 生成报告 → 导出 Markdown/PDF/Word → 在同一会话创建第二个研究版本 → 删除会话。其余单元测试覆盖上下文摘要、意图路由、返工与重试、取消、错误分类、报告接口和会话删除。
