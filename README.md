# 竞品调研与产品方案助手

一个面向个人本地使用的多智能体产品研究工作台。你可以上传 PDF、DOCX 和 MD，直接提问并查看原文摘录，也可以让研究、分析、产品和质疑四个 Agent 根据勾选的文档、联网搜索结果或两者共同生成竞品报告。页面实时展示任务进度，报告可在线阅读、复制或导出为 Markdown、PDF、Word。

[快速启动](#快速启动) · [文档问答](#会话资料与文档问答) · [模型价格](#模型价格与费用估算) · [检索评测](#手动评测检索效果) · [研究评测](#手动评测研究流程) · [本地开发](#本地开发与验证)

[服务自检](#服务自检) · [30 题采集与基线](#快速运行全部-30-题并手动设置-replay-基线) · [已有资料直接回放](#已有资料直接回放) · [查看逐题结果](#查看逐题结果) · [Agent 协作流程](#agent-协作流程) · [系统架构](#系统架构) · [项目结构](#项目结构)

## 功能概览

| 想做什么 | 操作 | 结果 |
|---|---|---|
| 核对手册中的规则 | 上传文档，勾选就绪资料，点击 **直接问资料** | 回答附带摘录、章节或 PDF 页码，证据不足时会提示 |
| 调研一款新产品 | 选择研究范围，描述产品想法并点击 **发送** | 四个 Agent 协作生成竞品对比、MVP 建议、待验证假设和来源 |
| 比较不同版本 | 修改目标市场或研究重点，点击 **按新条件重新研究** | 保留原报告和新版本，可分别复制或导出 |
| 评估资料检索效果 | 手动运行 `evals.retrieval` | 20 份文档、50 道题，对比四种检索策略 |
| 评估研究流程 | 手动运行 `evals.runner` | 30 道产品题，支持真实联网与固定搜索资料回放 |

例如，输入“请调研面向中国小团队的任务管理工具，重点比较任务分配和进度追踪”，研究 Agent 会尝试识别最多三款竞品。有资料缺口时，报告会注明需要进一步核实的内容。

工作台用 WebSocket 显示阶段进度，断线后按事件序号补取。研究中可以取消任务，正在进行的外部调用可能仍会完成。临时故障最多自动重试两次，失败或超过 20 分钟没有进度时可手动重试。系统从已保存的 LangGraph 检查点恢复研究。

## 快速启动

### 1. 配置服务

以下命令使用 PowerShell，在项目根目录执行。启动工作台需要 Docker Compose 和 Linux 容器环境。运行本机评测还需要 `uv`，建议使用与项目镜像一致的 Python 3.13。

首次使用时从 [.env.example](.env.example) 创建 `.env`。已有配置会保留。

```powershell
if (-not (Test-Path -LiteralPath .env)) {
    Copy-Item -LiteralPath .env.example -Destination .env
}
```

按要使用的功能填写 `.env`，各项配置可以逐步补齐。

| 用途 | 需要填写 |
| --- | --- |
| 普通对话、研究、Replay | `OPENAI_API_KEY`、`OPENAI_MODEL`，使用兼容服务时填写 `OPENAI_BASE_URL` |
| 联网研究、Live、采集固定资料 | 在聊天模型配置之外填写 `TAVILY_API_KEY` |
| 文档向量化、向量检索、语义记忆 | `EMBEDDING_API_KEY`、`EMBEDDING_BASE_URL`、`EMBEDDING_MODEL`，输出维度为 1024 |
| 检索重排 | `RERANK_API_KEY`、完整的 `RERANK_URL`，暂时不用时设 `RERANK_ENABLED=false` |

以下示例使用百炼北京的 [DashScope 地址](https://help.aliyun.com/zh/model-studio/base-url)。按需填写各自的密钥。聊天和嵌入使用各自的基础地址，SDK 会追加请求路径。重排客户端直接向完整的 [文本排序接口](https://help.aliyun.com/zh/model-studio/text-rerank-api) 发送请求。

```dotenv
# 聊天和研究
OPENAI_API_KEY=
OPENAI_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
OPENAI_MODEL=qwen-plus
OPENAI_STRUCTURED_OUTPUT_METHOD=auto

# 文档入库、向量检索和语义记忆
EMBEDDING_API_KEY=
EMBEDDING_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
EMBEDDING_MODEL=qwen3.7-text-embedding-flash
EMBEDDING_DIMENSIONS=1024

# 可选重排，暂不使用时设置 RERANK_ENABLED=false
RERANK_ENABLED=true
RERANK_API_KEY=
RERANK_URL=https://dashscope.aliyuncs.com/api/v1/services/rerank/text-rerank/text-rerank
RERANK_MODEL=qwen3-rerank

# 使用联网搜索时填写
TAVILY_API_KEY=
WEB_RESEARCH_LIMIT=12
WEB_REVISION_LIMIT=9
WEB_SNIPPET_CHARS=1000
```

**三组配置互相独立。** 即使基础地址相同，也要分别填入对应的密钥。嵌入模型必须支持 1024 维。仅用会话资料时可留空 Tavily 密钥。使用其他地域或业务空间专属域名时，按实际服务商和地域配置地址、密钥及[模型价格](#模型价格与费用估算)。

旧版升级时，确认已补填 `EMBEDDING_API_KEY` 和 `EMBEDDING_BASE_URL`。只填聊天密钥会导致文档无法向量化，普通聊天仍可以使用会话历史与摘要。如果终端需要临时覆盖项目里已成对配置的地址和密钥，请同时设置该模型的两项环境变量。

#### 聊天模型的结构化输出

`OPENAI_STRUCTURED_OUTPUT_METHOD` 默认为 `auto`，已有 `.env` 可以不填。它控制消息意图分类和四个研究 Agent 的结构化请求。普通文本对话、文档问答正文、嵌入和重排均不受影响。

| 配置值 | 行为 |
| --- | --- |
| `auto` | 优先复用已验证的模式。未知模型按 `json_schema` → `function_calling` → `json_mode` 尝试 |
| `json_schema` | 向模型服务提交 JSON Schema，要求按字段定义生成结果 |
| `function_calling` | 将字段定义作为工具参数，从返回的工具调用中解析数据，不实际执行工具 |
| `json_mode` | 使用 JSON Object 输出，将字段定义写入系统消息 |

三种固定模式均只使用指定方式。所有模式都保留 Pydantic 本地校验。若服务能接受请求却忽略格式要求，或只返回笼统的参数错误，可按该服务支持的能力手动固定模式。

- 在百炼官方 DashScope 接口上，`qwen-plus` 的自动模式优先使用[非思考模式下的 JSON Object](https://help.aliyun.com/zh/model-studio/qwen-structured-output)，若明确不支持，再尝试工具调用。其他服务不会收到百炼的 `enable_thinking` 参数。
- `auto` 仅在 HTTP 400 或 422 明确指出当前格式或工具调用参数不受支持时切换。超时、限流和服务端临时错误走任务重试。鉴权失败、Schema 定义错误和返回内容校验失败都不会触发模式降级。
- 按服务基础地址和模型名在进程内缓存通过校验的模式。API、Worker 和命令行评测各自维护缓存，进程退出后清空。手动固定模式会跳过缓存。

### 2. 构建并启动

```powershell
docker compose up --build -d
```

Compose 会启动 PostgreSQL/pgvector、Redis、MCP 搜索服务、FastAPI、ARQ worker 和 Nginx 前端。API 容器启动时会执行 Alembic 数据库迁移。

### 3. 打开工作台

在浏览器访问 [http://127.0.0.1:5173](http://127.0.0.1:5173)，输入普通问题或产品调研想法。系统会判断消息意图；发起研究时可填写目标市场。历史会话可在页面选择恢复，也可确认后删除。API 文档可在 [http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs) 查看。

### 配置更新与维护

仅修改 `.env` 后，重新创建读取它的容器。前端状态卡显示模型配置是否齐全，无法验证地址路径、密钥权限或账户余额。命令行评测每次启动时重新读取配置。

```powershell
docker compose up -d --force-recreate api worker mcp
docker compose ps
docker compose logs --tail 100 api worker mcp
```

停止服务可运行 `docker compose down`。PostgreSQL 和 Redis 数据保存在 Compose 卷中，删除卷会清除本地记录。

### 服务自检

启动完成后，在 PowerShell 中检查 API、数据库、队列和模型配置。下面两条命令不会发起搜索或模型请求。

```powershell
Invoke-RestMethod http://127.0.0.1:8000/health
Invoke-RestMethod http://127.0.0.1:8000/api/system/status | ConvertTo-Json -Depth 4
```

- `/health` 返回 `status: ok` 表示 API 进程可响应。再看 `postgres.healthy` 和 `redis.healthy`，两者分别来自数据库查询和 Redis 连通性检查。
- `configured` 表示本地配置检查结果。重排还要看 `rerank_model.enabled`。如果任务长时间停在排队阶段，请检查 `docker compose ps` 和 `docker compose logs --tail 100 worker`。
- 默认工作台通过 Nginx 同源代理访问 `/api/`。如果单独启动前端并跨域访问 API，把 `FRONTEND_ORIGIN` 设为浏览器实际访问的协议、主机和端口，例如 `http://127.0.0.1:5173`。API 的监听地址和端口由 Uvicorn 启动参数决定。

## 会话资料与文档问答

完成[快速启动](#快速启动)后即可上传资料。API 容器启动时自动应用 `0005_documents` 迁移，本机开发时请先执行 `uv run alembic upgrade head`。

1. 打开工作台，在新会话或历史会话中点击 **上传资料**。可多选文本型 PDF、DOCX 和 UTF-8 编码的 MD。每份最大 10 MB，PDF 最多 300 页，不做 OCR。正文最多 50 万字符、2,000 个片段。相同文件在同一会话内只入库一次。
2. 等待后台处理。页面显示排队、解析、切分、向量化和就绪状态。处理失败会显示原因，修复配置后可以重试。长时间无进度的作业在 20 分钟后也可重试。
3. 默认勾选全部已就绪的资料。输入问题，点击 **直接问资料**，只在勾选范围内查找答案，不启动研究任务，也不调用 Tavily。例如上传[青禾采购手册](evals/datasets/retrieval_v1/corpus/D01_青禾采购_审批与撤回手册.pdf)，询问“青禾的 PO-17A 应交给谁处理？”可在第 1 页的“工作流编号”核对答案。
4. 使用 **发送** 由系统判断研究、追问或普通聊天。选择资料模式时，资料追问使用文档检索。要生成报告可明确写“请做竞品调研，比较两套采购审批流程”。研究时按下表选择范围。

| 研究范围 | 证据来源 |
|---|---|
| 仅联网搜索 | 只用 Tavily，编号为 S1、S2 等。没有上传资料时默认选择此项 |
| 仅会话资料 | 只查勾选的资料，编号为 D1、D2 等。返工补查也不会联网搜索 |
| 联网搜索 + 会话资料 | 并发查找公开资料和文档。有资料时默认选择此项，一路失败时显示提示 |

未勾选任何就绪资料时，包含文档的研究会提示重新选择。研究任务会固定提交时的文档 ID。进行中的研究所用文档须等研究结束或取消后再删除。删除文档会清除原文件、片段和向量，已有报告及对话保留当时的引用快照。删除整个会话会一并清理历史记录。引用包含文件名、片段序号、可识别的章节、PDF 页码和原文摘录，报告导出也保留这些信息。

**数据边界**　原文件存放在 PostgreSQL 中，API 和 worker 不需要共享文件夹。文档向量与会话语义记忆分表保存。使用云端模型时，正文片段会发送给嵌入模型，候选片段会发送给重排服务，问题和入选摘录会发送给聊天模型。仅会话资料模式也会使用这些模型。请只上传允许发送给对应服务商的资料。

### 检索配置

#### 如何配置 Rerank

按[快速启动](#快速启动)填写 `RERANK_API_KEY` 和 `RERANK_URL`。重排默认开启，模型名留空时会使用 `qwen3-rerank`。只填 `/compatible-mode/v1` 基础路径会导致重排请求失败。使用业务空间专属的兼容接口时，请按[官方接口说明](https://help.aliyun.com/zh/model-studio/text-rerank-api)填写对应域名和完整路径。

项目用 Bearer 密钥发起 POST 请求。以 `/text-rerank` 结尾的地址使用[百炼原生请求体](https://help.aliyun.com/zh/model-studio/text-rerank-api)，其他地址将 `model`、`query`、`documents`、`top_n` 和 `return_documents` 放在请求体顶层。响应需要在 `results` 或 `output.results` 中为每个候选片段返回从 0 开始的 `index` 和 0 到 1 之间的 `relevance_score`。

仅更换重排模型无需重新上传文档。更新配置后按[配置更新与维护](#配置更新与维护)重新创建容器，或重启本机 API 和 worker。

#### 可选的检索参数

下表列出代码默认值，沿用默认值时无需写入 `.env`。

| 配置项 | 默认值 | 作用 |
|---|---:|---|
| `RAG_CHUNK_SIZE` | 600 | 单个正文片段的字符上限 |
| `RAG_CHUNK_OVERLAP` | 80 | 同一段落组内相邻片段的重叠字符数 |
| `RAG_VECTOR_MIN_SCORE` | 0.35 | 未重排时，仅由向量检索召回的片段需达到的最低相似度 |
| `RERANK_MIN_SCORE` | 0.3 | 重排成功后保留片段的最低相关性分数 |

- 文档按页码和标题分段，在长度上限内优先保留自然段和完整句子，必要时按字数截断。重叠长度须小于片段长度的一半。调整切分参数只影响新索引，修改嵌入模型后应重新上传需要检索的旧文档。
- 向量侧用 pgvector 余弦距离，关键词侧用 jieba 中文分词、PostgreSQL 全文检索与 GIN 索引。两路各取 20 个片段，按 `Σ 1/(60 + 排名)` 融合，最多 15 条进入重排。按重排分数过滤、去重后最多返回 5 条，可以为空。
- 向量或关键词一路出错时使用另一路。重排失败时保留召回排名，未经过重排的纯向量命中需达到相似度门槛。两路均失败时明确提示检索不可用。默认阈值尚未通过真实评测校准。

## 模型价格与费用估算

两套评测都按模型全名读取 [evals/pricing.json](evals/pricing.json)。单价统一为**人民币元 / 百万 Token**，采用阿里云百炼华北 2（北京）的在线推理公开原价。`.env` 只需要配置模型和连接信息，无需填写价格。

| 模型 | 单次请求输入 Token | 普通输入 | 缓存命中输入 | 输出 |
|---|---:|---:|---:|---:|
| [qwen-plus](https://help.aliyun.com/zh/model-studio/qwen-plus) | ≤ 128,000 | 0.8 | 0.16 | 2 |
| qwen-plus | 128,001～256,000 | 2.4 | 0.48 | 20 |
| qwen-plus | 256,001～1,000,000 | 4.8 | 0.96 | 48 |
| [qwen3.7-text-embedding-flash](https://help.aliyun.com/zh/model-studio/qwen3-7-text-embedding-flash) | 固定单价 | 0.125 | — | 不计费 |
| [qwen3-rerank](https://help.aliyun.com/zh/model-studio/qwen3-rerank) | 固定单价 | 0.5 | — | 不计费 |

### 研究评测如何计费

研究评测统计各个 Agent 的聊天模型调用。按 [qwen-plus 默认非思考模式](https://help.aliyun.com/zh/model-studio/deep-thinking/) 和[官方计价区间](https://help.aliyun.com/zh/model-studio/model-pricing)，每次请求用总输入量选定一档，整次请求使用该档单价。缓存命中部分按缓存单价计算，未返回缓存明细时按普通输入估算。

例如，一次请求输入 10,000 Token，其中 2,000 命中缓存，输出 2,000 Token，估算费用为 `(8000 × 0.8 + 2000 × 0.16 + 2000 × 2) ÷ 1000000 = 0.01072 元`。报告汇总成功、失败、重试和返工中有用量记录的调用。缺少用量或价格时，完整费用显示为未知，已知金额另列。

### 检索评测如何计费

- **建库费用**按文档向量化用量计算，单独记录为 `index_cny`。每轮重新建库，`--limit` 和 `--cases` 只限制问题数量。`--strategy all` 的四组策略共用一次建库。
- **查询费用**按每组实际调用的查询向量化和重排用量相加。重排取服务端返回的 `usage.total_tokens`，其中包含查询和候选文档的用量。仅关键词策略不调用模型。
- **整轮费用**为一次建库费用加上各组查询费用。比如建库使用 100,000 Token，查询向量化使用 1,000 Token，重排使用 50,000 Token，合计 `0.0125 + 0.000125 + 0.025 = 0.037625 元`。这些数字仅用于演示计算。某项缺少价格或用量时，请勿将未知金额按零计算。

切换模型后，在 `pricing.json` 中添加与模型名完全一致的条目。`currency` 填写币种，`input_per_million` 和 `output_per_million` 填写对应单价。聊天模型可选填 `cached_input_per_million` 和按 `above_input_tokens` 从小到大排列的 `tiers`，当单次总输入严格超过对应阈值时进入下一档。检索评测当前只计算 CNY 固定输入单价。

以上估算只覆盖对应的命令行评测，不含工作台日常请求、Tavily 搜索费用、免费额度或折扣。切换地域、计费方案或思考模式时，请重新核对单价。实际费用以服务商账单为准。

## 手动评测检索效果

检索评测独立于 30 题研究评测，手动触发，不调用聊天模型或 Tavily，也无需业务 worker。若尚未启动工作台，先在项目根目录启动数据库并应用迁移。评测用户需要创建 schema 的权限。

```powershell
docker compose up -d --wait postgres
uv run alembic upgrade head
uv run python -m evals.retrieval --help
```

| 策略 | 检索方式 | 需要的模型 |
|---|---|---|
| `keyword` | jieba 分词与 PostgreSQL 全文检索 | 无 |
| `vector` | pgvector 余弦相似度检索 | 嵌入 |
| `hybrid` | 两路召回加 RRF 融合 | 嵌入 |
| `rerank` | 混合检索后重排 | 嵌入、重排 |
| `all` | 以上四组逐一运行 | 嵌入、重排 |

除 `keyword` 外，执行评测会调用实际模型并可能产生费用。评测在 `agentd_retrieval` 独立 schema 内构建临时索引，结束时清理本次的会话和索引。以下命令按需选择，**无需全部执行**。

```powershell
# 可以先选少量题检查配置，仍会对全部 20 份文档建库
uv run python -m evals.retrieval --strategy rerank --cases R01,R07,R39

# 完整对照实验，四组共享一次文档建库，各自独立检索
uv run python -m evals.retrieval --strategy all

# 单独运行一种策略，支持 --limit 或 --cases
uv run python -m evals.retrieval --strategy keyword --limit 5
uv run python -m evals.retrieval --strategy vector
uv run python -m evals.retrieval --strategy hybrid
uv run python -m evals.retrieval --strategy rerank

# 查看历史后，将下方的 RUN_ID 替换为实际运行编号
uv run python -m evals.retrieval --list
uv run python -m evals.retrieval --baseline RUN_ID
```

完成检索后，在 `evals/artifacts/rag/results/<运行编号>/` 生成 `report.md` 和 `result.json`。只有完整、无失败且无降级的 50 题运行可设为基线。检索评测没有续跑选项，中断后需重新运行。以策略为单位保存基线，后续同策略全量运行自动展示“本次值减基线值”。部分题目不和全量结果比较。出现逐题错误或检索降级时，命令会在写完报告后以非零状态退出。若出现“重排不可用”，请核对完整请求路径、密钥、模型权限和响应字段。降级结果无法代表重排效果。配置检查失败或建库失败时不会生成完整报告。

运行 `uv run python -m evals.retrieval --list` 时，每条记录会列出它当前作为基线的策略。如果用 `--strategy all` 跑完 50 题，执行一次 `--baseline RUN_ID` 会分别保存这轮包含的四种策略。只跑一种策略时，仅更新对应策略的基线。基线文件位于 `evals/artifacts/rag/baselines/retrieval_v1_策略名.json`。

[检索评测集 V1](evals/datasets/retrieval_v1) 使用原创虚构业务资料。5 份 PDF、5 份 DOCX 和 10 份 MD 对应精确匹配、语义匹配、跨段落、多文档及无答案问题各 10 道。启动前校验文件摘要，仅 `corpus/` 参与建库，仅 `questions.json` 的问题文本用于检索。`gold.json` 中的参考答案和 63 处证据用于事后评分。片段边界改变后仍按文档、页码、章节和去除空白后的原文匹配。

| 指标 | 口径 |
|---|---|
| Recall@5 | 前 5 个片段覆盖的标准文档比例，按有答案题取平均 |
| Hit Rate@5 | 有答案题中至少找到一处标准证据的比例 |
| MRR@5 | 第一处正确证据的排名倒数均值，未命中为 0 |
| 关键证据覆盖率 | 召回的标准证据数除以应召回的标准证据总数 |
| 无答案误召回率 | 无答案题中仍返回片段的比例，衡量检索过滤，不代表模型回答错误率 |
| 平均耗时和费用 | 查询耗时包含向量化、数据库检索和适用的重排。建库费用单列，查询费用按实际返回用量估算，缺价或缺用量显示为未知 |

失败题单列，排除在质量指标之外。降级题计入结果并标明原因。仅关键词策略跳过所有向量化和重排，不产生模型费用。V1 以短篇业务手册为主，未覆盖大文件压力测试。

## 手动评测研究流程

在项目根目录运行命令。修改代码、换模型、启动项目均不会触发评测。**Live 真实调用搜索服务和聊天模型，Replay 只复用搜索资料，仍会调用聊天模型。** 首次试用可以先选少量题。查询历史、比较已有报告和设定基线无需调用外部服务。

### 第一步　选择评测模式

| 你想做什么 | 使用方式 | 会产生哪些调用 |
| --- | --- | --- |
| 准备独立的固定资料 | `--prepare-fixtures` | Tavily 搜索和一次竞品识别，不生成研究报告 |
| 离线核对资料文件 | `--check-fixtures v1` | 只读本地文件 |
| 只重采异常或未完成题 | `--retry-fixtures v1` | 调用搜索与模型，写入新版本 |
| 检查完整研究流程 | `--mode live` | Tavily 搜索和聊天模型 |
| 对比模型或 Prompt 的改动，保持搜索资料相同 | `--mode replay` | 聊天模型，搜索结果从本地读取 |
| 查看历史、指定基线或比较两次已有结果 | `--list`、`--baseline`、`--compare` | 只读写本地文件 |
| 一次采集并回放全部 30 题 | `--prepare-and-replay` | 采集调用搜索和聊天模型，校验通过后回放再次调用聊天模型 |
| 离线整理已有固定资料 | `--refine-fixtures v1` | 从已有摘录生成新版本，不调用搜索或模型 |

### 第二步　确认模型与价格

确认 `OPENAI_MODEL` 与 [pricing.json](evals/pricing.json) 中的模型名完全一致。研究评测使用[聊天模型阶梯单价](#研究评测如何计费)，不调用文档向量化和重排服务。

对比模型或提示词时，先确认[结构化输出配置](#聊天模型的结构化输出)。`report.md` 在总览和逐题结果中列出实际请求模式及降级次数，对照报告也显示基线使用的模式。模式切换会增加请求次数，与任务重试和质疑返工分别计数。若服务未返回部分请求的用量，完整费用会显示为未知。

`result.json` 的 `structured_output_method` 保存配置值，`summary.output_methods` 按模式统计请求次数（含失败请求），`summary.fallbacks` 记录降级总数。每题的 `calls` 按顺序记录 Agent、实际模式 `method` 和触发本次切换的上一模式 `fallback_from`。直接命中缓存不计为降级。

### 已有资料直接回放

**先区分资料版本号和运行编号。** `--fixtures` 使用 `evals/artifacts/research/fixtures/` 下面的资料目录名，例如 `v6`。`--resume`、`--baseline` 和 `--compare` 使用 `evals/artifacts/research/results/` 下面的运行编号。下文的 `v6` 仅为示例，请换成自己的资料版本。

```powershell
# 只检查本地资料，不调用模型
$fixture = 'v6'
uv run python -m evals.runner --check-fixtures $fixture
```

检查输出中的题数和“完整基线资料”。`可用 3/3 题` 表示试采的三题都能读取，仍需采集 30 题才能定基线。若显示 `可用 30/30 题` 且 `完整基线资料 是`，可以直接使用下面的命令，跳过重新采集。

```powershell
# 已有完整资料时仅需数据库、Redis 和聊天模型。最后一条命令会产生模型费用。
docker compose up -d --wait postgres redis
uv run alembic upgrade head
uv run python -m evals.runner --mode replay --fixtures $fixture
```

比较不同模型或 Prompt 时请显式指定同一份资料。省略 `--fixtures` 时程序会读取 `evals/artifacts/research/fixtures/default_v2.json`，它指向的版本可能早于最近一次采集。

### 快速运行全部 30 题并手动设置 Replay 基线

已有项目在仓库根目录执行。需要本机 PostgreSQL、Redis、MCP 和已配置的聊天模型、Tavily。新环境先按上文完成环境配置和迁移。

```powershell
docker compose up -d --wait postgres redis mcp
uv run python -m evals.runner --prepare-and-replay
```

这个命令会真实消耗搜索和模型额度。它先重新采集全部 30 题，校验后自动选用**本轮刚生成的资料版本**执行 Replay。无需先跑 Live，也无需执行下面的分步采集。默认单题串行，`--concurrency 2` 仅改变回放并发。资料和评测结果逐题保存，旧版本保留。命令只在手动启动时运行，不自动设置基线。

结束时终端会给出 `report.md` 路径及带实际运行编号的基线命令。下例中的 `REPLAY_ID` 换成输出的运行编号。先看成功数、最终审核、引用核查、补搜缺口和费用，再决定是否设为基线。

```powershell
code .\evals\artifacts\research\results\REPLAY_ID\report.md
uv run python -m evals.runner --baseline REPLAY_ID
uv run python -m evals.runner --list
```

- 采集阶段若中断或出现资料异常，回放不会启动。用 `--retry-fixtures vN` 补采异常题，再用 `--mode replay --fixtures vM` 回放补采生成的版本。
- 回放阶段若中断，使用 `uv run python -m evals.runner --resume REPLAY_ID` 续跑。已经结束的失败题会计入指标。重新执行组合命令会再次付费采集。
- 比较模型或提示词时，使用 `uv run python -m evals.runner --mode replay --fixtures vN` 指定基线使用的同一份资料。设置基线时会复核资料哈希。旧结果仍可查看。

### 查看逐题结果

先用 `--list` 核对运行编号、模式、模型、题数和资料版本。下面的命令只读取本地结果，适用于 3 题试跑和 30 题全量评测。

```powershell
uv run python -m evals.runner --list
$runId = 'REPLAY_ID'  # 换成运行编号
$dir = Join-Path '.\evals\artifacts\research\results' $runId
Get-Content -Encoding UTF8 (Join-Path $dir 'report.md')
$run = Get-Content -Raw -Encoding UTF8 (Join-Path $dir 'result.json') | ConvertFrom-Json
$run.summary | Select-Object n, successes, fixture_errors, review_pass, coverage, ownership, support, revision, repair_success, seconds, avg_tokens, avg_cost

# 以第一题为例，按需换成其他题号
$case = $run.rows.case_001
$case.diagnostics | Format-List
$case.reviews | ConvertTo-Json -Depth 8
$case.report.citation_checks | ConvertTo-Json -Depth 8
```

1. 先核对 `n`、`successes`、`fixture_errors`。例如 30 题里有 2 题资料异常，其余 28 题全部成功，有效任务成功率为 100%，全量成功率为 93.3%。
2. 再看 `review_pass` 和 `repair_success`。有报告的题也可能未通过最终审核。遇到返工题，按顺序查看 `reviews`，对照首次质疑、修改目标和复审意见。
3. 最后用 `coverage`、`ownership` 和 `support` 区分引用是否齐全、是否属于对应竞品、摘录是否支持结论。抽查价格、数量或功能限制时，可从 `citation_checks` 找到引用编号，再和报告里的来源摘录核对。

### 第三步　准备与检查 Replay 固定资料

固定资料只需准备一次，后续不同模型或提示词可以复用同一版本。若只测 Live，可跳到下一步。请在仓库根目录操作，`.env` 需要聊天模型和 Tavily 配置。采集只依赖聊天模型和 MCP 搜索服务，无需业务数据库、Redis、嵌入或重排模型。

```powershell
docker compose up -d --wait mcp
uv run python -m evals.runner --prepare-fixtures --limit 3
uv run python -m evals.runner --check-fixtures v1
```

`v1` 表示第一次采集生成的目录名，资料**格式**为 V2。下文版本号都要替换成终端实际输出的版本。可以用 `--cases case_001 case_003` 代替 `--limit 3`。采集会真实消耗额度，每题一次广泛搜索、最多三次定向搜索和三次预采补搜。每题调用一次聊天模型识别候选竞品并预测证据缺口，输出模式降级可能增加请求。完整 30 题单次采集最多发起 210 次搜索，试采和重采的费用另计。

打开 `evals/artifacts/research/fixtures/v1/manifest.json` 查看时间、题集、搜索策略、模型、逐题哈希、搜索次数和模型用量。文件中的 `usage.cost` 为估算的聊天费用，未计入搜索费用。每份 `case_001.json` 包含以下资料池。

| 资料池 | 用途 | 目标数量 |
| --- | --- | --- |
| `discovery` | 记录广泛搜索结果和候选竞品发现依据 | 最多 8 条 |
| `research` | 冻结首轮研究证据，所有 Replay 使用相同资料 | 10～12 条 |
| `revision` | 独立预采功能边界、使用限制、套餐和隐私等证据 | 6～9 条 |

发现池、首轮池必须非空。补搜执行成功但没有相关结果时，策略 4 会保留空的补充池，并写入 `revision_status=no_relevant_results` 和 `revision_topics`。这种情况按证据缺口处理。资料池丢失、无说明的空池、搜索失败或文件损坏仍属资料异常。检查会验证题集、清单、逐题哈希及字段，列出各产品的来源数与缺口。条数仅为目标，检查通过无法保证每个问题都有答案。

已有 V2 快照时，可选用 `uv run python -m evals.runner --refine-fixtures v1` 离线清洗。程序验证原版，保留发现池和原始采集时间，在首轮池和补充池内分别重新判定归属、选段、分级、排序和去重，写入下一个空闲版本。清单中的 `parent_hash` 关联原版，`search_settings` 记录原采集设置，`refinement_settings` 记录清洗设置。本轮搜索和模型调用均为零。原文件和默认版本保持不变。清洗无法找回原先截掉的文字，也无法新增网页。

中断或某题异常时，执行 `uv run python -m evals.runner --retry-fixtures v1`。在采集模型、流程与策略配置相同的条件下，程序把合格文件复制到新版本，仅对原版本中的异常或未完成题重新采集。旧目录保留。清单整体损坏时无法安全复用，需另开一轮。修复 3 题试采集不会自动扩展到 30 题。

全量采集会重新采集全部 30 题。示例假设生成了 `v2`。若先执行过清洗或重采，请按本次输出替换下文的版本号。

```powershell
uv run python -m evals.runner --prepare-fixtures
uv run python -m evals.runner --check-fixtures v2
```

### 第四步　试跑 3 题并检查结果

沿用上文的 `.env` 配置，宿主机需能访问 PostgreSQL、Redis 和模型服务，Live 还需配置 Tavily 并启动 MCP。命令行会把 Compose 默认的 `http://mcp:8001/mcp` 映射为宿主机的 `http://127.0.0.1:8001/mcp`。评测进程自带专用 Worker，不需要启动前端、API 或业务 Worker。

```powershell
docker compose up -d --wait postgres redis mcp
uv run alembic upgrade head
uv run python -m evals.runner --help
```

按目的选择一个命令。Replay 仅从本地资料池读取网页证据，仍会将所选证据发给配置的聊天模型。

```powershell
# 使用试采版本的前三题
uv run python -m evals.runner --mode replay --fixtures v1 --limit 3

# 或者真实联网测试搜索与研究链路
uv run python -m evals.runner --mode live --limit 3
```

研究模型请求的超时保持 **90 秒**。遇到请求超时、临时连接故障、限流或服务端临时错误时，每题最多自动重试 2 次，分别等待 5 秒和 20 秒。模型密钥错误和结构化输出解析失败不会自动重试。评测重试会复用本轮已成功取得的搜索资料，质疑 Agent 要求补搜时单独处理。重试会增加耗时，也可能产生额外模型费用。

终端会显示搜索完成的资料条数和正在请求模型的 Agent。打开 `report.md` 的“异常与重试记录”，可区分搜索失败、模型请求失败和结构化输出解析失败。例如 `research · 模型请求失败` 且错误码为 `task_timeout` 表示研究员调用模型时超时。即使重试成功，`result.json` 的 `rows.<题号>.diagnostics` 也会保留每次异常的类型和重试等待时间。

把下文的 `TRIAL_ID` 替换为评测运行编号。打开报告查看成功题数、资料异常、补搜证据缺口、审核结果与模型费用。评测运行编号与资料版本号分开管理。

```powershell
uv run python -m evals.runner --list
Get-Content -Encoding UTF8 evals/artifacts/research/results/TRIAL_ID/report.md
uv run python -m evals.runner --mode replay --fixtures v1 --cases case_001 case_003
```

### 第五步　执行全量评测并手动指定基线

下面的 `LIVE_ID` 和 `REPLAY_ID` 分别使用 30 题全量联网评测和全量回放评测的运行编号。3 题试跑不能设置为基线。

1. 运行 `uv run python -m evals.runner --mode live` 评测全部 30 题。默认串行，可添加 `--concurrency 2`，范围为 1 到 4。建议对照实验保持相同并发数。
2. 查看 `evals/artifacts/research/results/运行编号/report.md` 和 `result.json`。前者列出指标、各 Agent 耗时和用量、失败题与退步项。后者保留逐题报告、来源摘录、调用记录、审核反馈、返工原因与配置版本。单题失败后继续，全部成功返回 0，存在失败返回 1。
3. 确认结果后，运行 `uv run python -m evals.runner --baseline LIVE_ID` 手动指定基线。只接受已结束且覆盖全部 30 题、至少有一份有效报告的运行。部分题可与基线中的同一批题比较。
4. 使用 `uv run python -m evals.runner --mode replay --fixtures v2` 单独评测 30 题固定资料，无需先跑 Live。首个完整且通过检查的 V2 版本写入 `default_v2.json`，以后省略 `--fixtures` 可复用它。Live 只保存运行记录，不生成或替换默认资料。完成后用 `--baseline REPLAY_ID` 单独设置回放基线。存在资料异常的运行不能设为基线。
5. 此后每轮自动对照启动时的匹配基线。不同模式、题集、评分版本、回放资料分别管理。旧结果与基线记录均保留。选择新的基线不改变之前的报告。

| 操作 | 命令 |
| --- | --- |
| 查看历史、当前基线和资料编号 | `uv run python -m evals.runner --list` |
| 继续中断的评测 | `uv run python -m evals.runner --resume RUN_ID` |
| 比较两次兼容的历史结果 | `uv run python -m evals.runner --compare OLD_ID NEW_ID` |

每完成一题都会原子保存结果。按 Ctrl+C 停止后，续跑会跳过已有结果的题目（包括已记录的失败题）。当时正在执行的题从头开始，之前未入档的调用可能已扣费。模型、结构化输出模式、提示词与输出结构、价格或资料变更后需另开一轮。旧版中断任务可通过 `--mode replay --fixtures` 复用已保存的 Live 搜索资料。历史对比要求旧结果覆盖新结果的题号，输出到新结果目录下的 `vs_旧编号.md`。

**续跑和新开一轮的区别**　`prompt_hash` 会校验结构化输出、工作流、搜索、资料采集、引用检查和审核等模块的源码。即使只重构代码，也可能影响 `--resume` 和 `--retry-fixtures`。遇到版本不匹配时，已有的完整资料通过检查后仍可用 `--mode replay --fixtures 版本号` 开新一轮。旧结果可以继续查看。

研究评测按模式、题集、评分版本、资料哈希和适用的资料格式匹配基线。更换模型或 Prompt 后可用同一版本资料比较。重新采集或离线清洗产生新哈希时，需要单独管理对应基线。

### 评测口径

题集仍为 V1，固定 6 个行业，每个行业 5 题，简单、中等、困难各 10 题。启动时校验内容。`review` 中的核查提示和参考产品只供人工检查。评分规则为 V3，固定资料格式为 V2，搜索策略为 4。旧报告和旧基线保留，跨评分版本或跨资料版本不做基线对比。

采集时按每个产品的首轮证据选择研究重点，同一题的不同竞品尽量覆盖不同主题，并在补搜词中带上该产品的证据重点。正文须匹配研究主题，处理同一文章不同入口和追踪参数。Replay 首轮读取 `research`，补搜只在 `revision` 里匹配。按产品原名或无歧义别名确定竞品，在局部正文中核对关键动作、对象、条件和文件格式。标题只参与排序，搜索词不充当证据。每个问题最多选 3 条。匹配步骤不调用搜索、Embedding 或 Rerank。搜索策略的效果可直接用固定资料结构、各竞品补充覆盖和离线回归测试验证，不依赖审核是否触发返工。

质疑按字段回到研究、分析或产品节点。修改现有竞品事实可以复用已有证据。需要补搜但没有新增证据时，系统复用现有资料删除或收窄无依据断言，再执行分析、产品和质疑；完成一轮返工后仍无法核实的表述转为限制说明，只有错引、无效编号、仍保留来源的硬错误或无依据数字继续阻断。报告保留完整来源，分析和审核按引用选取上下文。生成成功与审核通过分别统计。

清单哈希或题集不符时整轮停止。单题未采集、文件损坏或资料池缺失时，该题记录 `invalid_fixture` 并跳过模型调用。旧版 `evals/artifacts/research/fixtures/LIVE_ID.json` 仍可用 `--mode replay --fixtures LIVE_ID` 显式读取，若只有首次快照且触发补搜，记录 `missing_revision_fixture` 并单列资料异常，不会联网或修改旧文件。

| 指标 | 计算方式 |
| --- | --- |
| 有效任务成功率 | 成功生成有效报告的题数 ÷ 排除资料异常后的已结束题数。模型失败、超时等仍进入分母 |
| 全量成功率、资料可用率 | 分别以成功题数、排除资料异常后的有效题数除以全部已结束题数，报告同时显示已结束题数与计划题数 |
| 最终审核通过率、返工修复成功率 | 分别统计成功报告中最终审核通过的比例，以及有效返工题中复审通过的比例 |
| 候选厂商域名来源占比 | 已标记来源主体的网页中，归为候选厂商站点的比例。旧版缺少该字段时显示“—” |
| A 级来源占比 | 首次研究与实际补搜选中的分级网页中 A 级来源所占比例。采集检查统计两个冻结证据池的全量 |
| 事实引用覆盖率 | 成功报告中有可追溯来源的事实数 ÷ 应引用事实总数。统计竞品概览、目标用户、功能、差异点和比较事实。同一竞品内相同文本去重，比较项单独去重。网页编号须有 HTTP(S) 地址和摘录，文档编号须有版本、片段定位和摘录，证据内容是否支持结论由人工复核 |
| 原始引用归属正确率 | 修正前可确定竞品的有效引用中，属于对应竞品的比例。无法判定归属的来源不计入分母 |
| 事实引用支持率 | 经处理后通过局部文本、数值及动作关系规则的事实条目占比，按字段逐条统计。仅供筛查，无法替代人工核验。无可用数据时显示“—” |
| 质疑返工率 | 实际进入返工节点的题数 ÷ 完成首次质疑的题数。网络等故障的系统重试另计 |
| 平均耗时 | 成功题从创建会话、排队到读取落库报告的平均秒数，包含重试与返工时间。失败耗时单列 |
| 单题模型成本 | 所有题（含失败、重试、返工）的输入与输出 Token 分别乘以单价求和，再除以已结束题数。Tavily 及其他服务费用不计入模型成本 |

在 `result.json` 的 `rows.case_001.report.citation_checks` 可以查看每项原始引用、无效编号、错配、弱关联、自动补引及保留编号。系统只有在同一竞品摘录与陈述高度匹配时才补引，无法核实的内容会保留提示。

评测复用任务创建、ARQ、LangGraph 和 PostgreSQL 持久化逻辑，每题独立会话与队列。首次执行自动创建 `agentd_eval` schema，数据库用户需有创建权限。自动重试使用进程内检查点。评测不进入普通会话和 WebSocket。耗时包含外部模型及搜索请求，跳过浏览器、工作台 HTTP 接口和聊天意图识别。搜索快照、运行结果和基线只在本地保存，已从 Git 和 Docker 构建上下文排除。

## 技术栈与设计思路

| 技术 | 在项目中的用途 | 选择原因 |
| --- | --- | --- |
| Python、FastAPI | 提供异步 HTTP API、会话/任务/报告接口和 WebSocket | 支持异步调用和实时事件推送 |
| LangChain | 连接兼容 OpenAI API 的聊天模型、结构化输出和嵌入模型 | 将模型调用封装为可配置的组件，便于替换服务商 |
| LangGraph | 编排研究、分析、产品建议、质疑和返工节点 | 工作流有明确状态、分支和检查点，可单独追踪阶段进度并从检查点恢复 |
| MCP | 通过协议连接研究工具；Tavily 被封装为 `search_web` 工具 | 将 Agent 的决策与工具服务实现分离，工具可独立发现和测试 |
| Tavily API | 搜索公开网页并返回来源摘录 | 为竞品研究提供外部资料入口，并保留链接供人工核对 |
| ARQ、Redis | ARQ/Redis 承载独立后台任务队列和有限重试；Redis Pub/Sub 发布任务进度事件 | 长时间模型/搜索任务不占用 HTTP 请求；临时故障可延迟重试，实时事件可推送到浏览器 |
| PostgreSQL、SQLAlchemy、Alembic | 持久化会话、消息、任务、事件、来源和报告，并管理迁移 | 以关系数据保存可查询的业务状态和历史 |
| pgvector | 保存及检索会话语义记忆和文档向量 | 为后续追问提供相关历史片段，同时保留会话作用域和来源引用 |
| Docker、Docker Compose | 启动本地依赖与服务；沙箱示例使用受限容器执行固定文本统计 | 让开发环境可重复，并展示最小权限、无网络和资源上限等隔离实践 |
| 原生 HTML、CSS、JavaScript、Nginx | 提供响应式工作台，并将 `/api` 代理至后端 | 保持首版前端轻量，减少构建链路，页面可直接由 Nginx 提供 |
| pypdf、python-docx、jieba | 解析正文、按结构切分、中文分词 | 保留原文定位，用 PostgreSQL 全文索引检索关键词 |
| ReportLab、python-docx | 从 Markdown 报告生成 PDF 和 DOCX | 让同一份报告内容可供网页阅读和文件分发 |

聊天、嵌入和重排各自使用独立的服务地址、API 密钥和模型名，可以分别接入不同的服务商。嵌入模型须支持 1024 维输出。详见[检索配置](#检索配置)。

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
2. **分析 Agent** 比较竞品的目标用户、核心功能和差异；证据不充分时把缺口写入结果。
3. **产品 Agent** 基于输入和对比提出目标用户、核心场景及 MVP 功能，并把未验证的业务前提列为假设。
4. **质疑 Agent** 检查事实是否引用来源、识别冲突与无依据断言，并给出修正目标：补充资料、修改分析、修改方案或无需返工。需要访谈的假设及无法解决的资料缺口直接写入报告。一次研究最多自动返工一次；补充资料会从研究节点继续，分析和方案修改则从对应节点继续。
5. **报告生成** 将竞品、分析、建议、假设、限制和来源合并为结构化内容及 Markdown。

补搜没有找到新证据时，研究 Agent 会沿用已有资料，删去或收窄无法支撑的断言。复审会检查目标内容是否真的改变，以及上轮要求修正的事实是否原样保留。修正完成且没有阻断性错误时，剩余疑问会列入限制说明。阅读报告时可同时检查审核结论和这些限制。

LangGraph 状态显式保存任务输入、来源、竞品、分析、方案、审核意见和返工次数。每个角色使用结构化输出模型，减少后续节点依赖自由文本猜测字段。

#### 两阶段搜索与定向补搜

联网研究、联合研究、Live 和固定资料采集共享 [网页检索逻辑](backend/app/orchestration/web_search.py)。仅使用会话资料时跳过网页搜索和竞品发现。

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

接口层接收请求并快速返回任务 ID；ARQ worker 执行耗时的研究流程。任务和事件先写入 PostgreSQL，再发布 Redis 实时事件。浏览器通过 WebSocket 收到阶段更新；重连时可按事件序号从数据库补取。PostgreSQL 是会话、报告和事件的持久数据来源；Redis 用于后台任务队列和消息通知。任务取消、错误分类和运行状态检查都通过独立接口完成，避免把基础设施细节暴露给页面。

## 数据与上下文

- 每个会话保留原始消息和一份持续更新的摘要。普通聊天按约 6,000 Token 的预算选择近期消息，旧消息退出窗口时只增量更新摘要。已配置嵌入模型时，系统还会检索同一会话内相关的用户输入。
- 文档问答只用勾选范围内的片段作为证据。上一条用户问题帮助理解“它”“这款产品”等指代。回答没有有效的文档引用时，页面提示资料不足。
- 研究任务独立保存输入、事件、来源、结构化报告和 Markdown。删除整个会话会一并清理消息、摘要、语义记忆、文档、研究版本和检查点。请先取消或等待进行中的研究结束。

### 任务进度与断线恢复

研究任务创建后，响应中的 `id` 就是下方路径中的 `{task_id}`。查看历史进度可请求 `GET /api/tasks/{task_id}/events?after=5`，实时订阅使用 `/api/tasks/{task_id}/events/ws?after=5`。这里的 `5` 是客户端最后收到的事件序号，首次连接可以从 `0` 开始。

系统先把事件写入 PostgreSQL，再通过 Redis 发布通知。重新连接时按序从数据库补发后续事件。实时通知出现跳号时也会补查，已发送的序号会跳过。命令行评测使用独立队列，评测事件不会推送到工作台。

## Docker 沙箱边界

沙箱示例在独立容器中统计输入文本的字符数和行数，不执行网页脚本、用户提供的程序或任意 Shell 命令。容器关闭网络、使用非 root 用户、只读根文件系统、移除 Linux capabilities，并设置 CPU、内存、进程和运行时间限制；不挂载宿主目录或 Docker socket，也不向容器传递模型和 Tavily 密钥。

Tavily 搜索本身是外部 API 调用，不能据此称为“已在沙箱中运行”。容器隔离可以降低部分执行风险，但不等于绝对安全。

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

本机 API 可通过 [Swagger UI](http://127.0.0.1:8000/docs) 测试。仓库内的 Nginx 配置将 `/api/` 代理到 Compose 网络中的 `api:8000`。使用网页工作台时建议按[快速启动](#快速启动)启动整套服务，避免本机进程与容器同时占用端口。

部分测试会连接数据库和 Redis。请将 `DATABASE_URL`、`REDIS_URL` 指向专用测试服务并完成迁移。前端语法检查需要 Node.js。

```powershell
uv run python -m pytest -q
uv run ruff check backend evals
uv run ruff format --check backend evals
node --check frontend/main.js
node --check frontend/documents.js
```

## 测试覆盖

在项目根目录运行以下命令，可用模拟用量验证聊天计费档位、缓存计价、文档证据定位和两套评测的评分规则。命令仅运行本地测试，不会启动真实评测。

```powershell
$env:AGENTD_EVAL_INTEGRATION = '0'
uv run python -m pytest -q backend/tests/test_evaluations.py backend/tests/test_knowledge.py
```

需要验证真实队列和数据库时，先配置独立的测试数据库和 Redis，完成迁移，再将 `AGENTD_EVAL_INTEGRATION` 改为 `1` 并重复上述 pytest 命令。聊天、嵌入、重排和联网搜索仍使用模拟服务。

- [研究评测测试](backend/tests/test_evaluations.py)使用 ARQ、Redis 和 PostgreSQL，模拟 30 题 Live 和 Replay。测试结果写入 pytest 临时目录，数据库记录保留在测试库的 `agentd_eval` 中。
- [知识库测试](backend/tests/test_knowledge.py)检查独立模型配置、63 处证据定位、四种策略、基线差值、文档上传重试、会话隔离和删除后的引用快照。
- [完整研究流程测试](backend/tests/test_full_workflow.py)在完整测试套件中验证报告生成、三种格式导出、同一会话创建新版本和删除会话。
- [来源质量测试](backend/tests/test_search_quality.py)覆盖候选厂商域名、页面类型、来源分级、正文选段和搜索范围。
- [引用与审核测试](backend/tests/test_evidence_quality.py)覆盖事实与摘录的关联、引用修正、补搜主题选择和返工复审。
- [任务管理测试](backend/tests/test_task_management.py)和[重试测试](backend/tests/test_retry.py)覆盖取消、事件跳号补发、重复通知过滤和入队失败后的连接关闭。

## 项目结构

| 目录 | 主要内容 |
|---|---|
| [backend/app](backend/app) | FastAPI 接口、Agent 编排、文档检索、记忆和后台任务 |
| [backend/mcp_server](backend/mcp_server) | Tavily 搜索工具 |
| [backend/migrations](backend/migrations) | Alembic 迁移 |
| [backend/tests](backend/tests) | 单元测试和集成测试 |
| [evals](evals) | 两套手动评测的命令行入口和模型价格表 |
| [evals/research](evals/research) | 30 题 Live 与 Replay、固定资料、运行记录和研究报告 |
| [evals/rag](evals/rag) | 50 题文档检索、四种策略评分和对比 |
| [evals/common](evals/common) | 隔离数据库会话、价格校验和文件读写 |
| [evals/datasets](evals/datasets) | 冻结的题集、原始文档和标准证据 |
| [frontend](frontend) | 工作台页面和 Nginx 代理 |

### 本地评测文件

评测脚本将运行时生成的文件保存在 `evals/artifacts/`，该目录由程序按需创建，已从 Git 和 Docker 构建上下文中排除。备份或转移评测历史时，请保留完整目录。研究基线通过运行编号引用历史结果，Replay 还需要对应的固定资料。

| 内容 | 研究评测 | RAG 检索评测 |
| --- | --- | --- |
| 搜索资料 | `research/fixtures/`，含版本目录和默认版本指针 | 直接使用冻结语料 |
| 逐次报告 | `research/results/运行编号/` | `rag/results/运行编号/` |
| 当前基线 | `research/baselines/`，历史记录在 `history/` | `rag/baselines/`，每种策略单独保存 |

从旧目录升级时，如果尚未迁移，请先备份并停止正在运行的评测。把原 `evals/results/` 下的 `retrieval/` 子目录移到 `evals/artifacts/rag/results/`，把原 `evals/baselines/` 下的 `retrieval_v1_*.json` 移到 `evals/artifacts/rag/baselines/`。剩余的 `results/`、`baselines/` 和 `fixtures/` 按原名移入 `evals/artifacts/research/`。已有同名文件时先比对内容，避免覆盖。迁移完成后可用两条 `--list` 命令确认运行编号和基线。

<details>
<summary>展开查看文件说明</summary>

```text
.
├── .gitattributes                             # 保留检索评测集的原始字节和换行
├── .dockerignore                              # 构建 Docker 镜像时排除本地密钥、缓存和版本库文件
├── .env.example                               # 环境变量模板；复制为 .env 后填写本机模型与 Tavily 配置
├── .gitignore                                 # 排除密钥、开发缓存、构建产物和本地规划文档，避免提交到 Git
├── Dockerfile                                 # 构建 FastAPI、MCP 服务和 worker 共用的 Python 应用镜像
├── README.md                                  # 项目功能、启动方法、模型费用、评测和代码导航
├── alembic.ini                                # Alembic 数据库迁移工具配置
├── compose.yaml                               # 编排 PostgreSQL、Redis、API、worker、MCP 和前端服务
├── pyproject.toml                             # Python 项目元数据、依赖组及 pytest/Ruff 配置
├── uv.lock                                    # 锁定 Python 依赖版本，保证安装结果可复现
├── evals/
│   ├── __init__.py                            # 评测模块
│   ├── runner.py                              # 研究评测入口 python -m evals.runner
│   ├── retrieval.py                           # 检索评测入口 python -m evals.retrieval
│   ├── pricing.json                           # 共用模型价格表
│   ├── datasets/
│   │   ├── research_v1.json                   # 已冻结的 30 题和人工核查要点
│   │   └── retrieval_v1/                      # 冻结文档、提问和标准证据
│   ├── common/
│   │   ├── __init__.py
│   │   ├── database.py                        # 研究与检索评测共用的隔离数据库会话
│   │   ├── pricing.py                         # 读取并校验模型价格和计费档位
│   │   └── storage.py                         # 路径、文件读取和原子写入
│   ├── research/
│   │   ├── __init__.py
│   │   ├── runner.py                          # 手动执行、恢复、指定基线和历史比较
│   │   ├── fixtures_v2.py                     # 版本化采集、离线完整性检查和异常题重采
│   │   ├── execution.py                       # 独立队列、回放、模型用量与执行事件
│   │   ├── metrics.py                         # 逐题评分和批次统计
│   │   ├── storage.py                         # 版本校验、研究结果与基线管理
│   │   └── report.py                          # Markdown 报告和对比
│   ├── rag/
│   │   ├── __init__.py
│   │   ├── runner.py                          # 独立建库、检索评测与基线比较
│   │   └── metrics.py                         # 证据定位、评分和报告
│   └── artifacts/                             # 本地生成，不随仓库分发
│       ├── research/                          # fixtures、results、baselines
│       └── rag/                               # results、baselines
├── backend/
│   ├── __init__.py                            # backend Python 包标记
│   ├── app/
│   │   ├── __init__.py                        # app Python 包标记
│   │   ├── config.py                          # 读取并校验模型、数据库、Redis、Tavily 等环境配置
│   │   ├── main.py                            # 创建 FastAPI 应用、注册接口和生命周期资源
│   │   ├── agents/
│   │   │   ├── __init__.py                    # agents Python 包标记
│   │   │   ├── schemas.py                     # 定义 Agent 结构化输出及消息意图数据模型
│   │   │   └── structured.py                  # 选择结构化输出模式并处理校验错误
│   │   ├── api/
│   │   │   ├── __init__.py                    # api Python 包标记
│   │   │   ├── conversation.py                # 意图分类、普通对话及文档问答
│   │   │   ├── documents.py                   # 上传、列表、重试、选择与删除资料
│   │   │   ├── reports.py                     # 查询研究报告及其来源信息
│   │   │   ├── sessions.py                    # 列出、读取和删除会话及其关联数据
│   │   │   ├── tasks.py                       # 创建、取消、重试任务，查询状态和事件并提供 WebSocket 实时流
│   │   │   └── system.py                      # 返回模型、Tavily、数据库和 Redis 的轻量状态
│   │   ├── application/
│   │   │   ├── __init__.py                    # application Python 包标记
│   │   │   ├── events.py                      # 将任务事件持久化到 PostgreSQL 并发布 Redis 通知
│   │   │   ├── export.py                      # 将报告导出为 Markdown、PDF 和 DOCX
│   │   │   ├── retry.py                       # 判断任务故障是否适合自动重试并定义等待间隔
│   │   │   └── task_errors.py                 # 将后台异常转换为稳定错误类别和用户提示
│   │   ├── domain/
│   │   │   ├── __init__.py                    # domain Python 包标记
│   │   │   └── models.py                      # SQLAlchemy 会话、消息、任务、事件、报告与记忆实体
│   │   ├── infrastructure/
│   │   │   ├── __init__.py                    # infrastructure Python 包标记
│   │   │   ├── embeddings.py                  # 语义记忆与文档检索共用的嵌入客户端
│   │   │   ├── database.py                    # 创建数据库连接和会话工厂
│   │   │   ├── redis.py                       # 创建 Redis 异步客户端
│   │   │   └── sandbox.py                     # 在受限 Docker 容器中执行固定的文本统计示例
│   │   ├── knowledge/
│   │   │   ├── __init__.py                    # 会话资料模块
│   │   │   ├── parser.py                      # 文件校验、解析和切分
│   │   │   ├── ingestion.py                   # ARQ 入库、分词与索引
│   │   │   ├── retrieval.py                   # 双路召回、排名融合和去重
│   │   │   ├── reranker.py                    # 重排请求和响应校验
│   │   │   └── evidence.py                    # 来源编号和引用快照
│   │   ├── memory/
│   │   │   ├── __init__.py                    # memory Python 包标记
│   │   │   ├── context.py                     # 估算上下文预算、裁剪近期历史并组装模型上下文
│   │   │   ├── semantic.py                    # 提取、写入并按会话检索 pgvector 语义记忆
│   │   │   └── summary.py                     # 每个会话维护一份当前摘要，只增量总结新退出窗口的消息
│   │   ├── orchestration/
│   │   │   ├── __init__.py                    # orchestration Python 包标记
│   │   │   ├── citations.py                   # 引用核验、证据关联和自动补引
│   │   │   ├── review.py                      # 审核约束、返工目标与复审
│   │   │   ├── search_quality.py              # 来源判定、正文选段和缺失主题选择
│   │   │   ├── graph.py                       # 定义 LangGraph 状态、Agent 节点、审核路由和有限返工
│   │   │   └── web_search.py                  # 两阶段搜索、来源分级和固定证据匹配
│   │   └── workers/
│   │       ├── __init__.py                    # workers Python 包标记
│   │       ├── research.py                    # ARQ 后台研究任务入口及任务执行逻辑
│   │       └── run.py                         # 启动 ARQ worker 并注册任务函数
│   ├── mcp_server/
│   │   ├── __init__.py                        # mcp_server Python 包标记
│   │   └── server.py                          # MCP 服务入口，提供 Tavily 网页搜索工具
│   ├── migrations/
│   │   ├── env.py                             # 连接应用模型与 Alembic 迁移执行环境
│   │   ├── script.py.mako                     # 新建迁移文件时使用的 Alembic 模板
│   │   └── versions/
│   │       ├── 0001_initial.py                # 创建应用初始数据表和索引
│   │       ├── 0002_memory_vector_1024.py     # 将语义记忆向量列迁移为 1024 维
│   │       ├── 0003_single_current_summary.py # 每个会话只保留一份当前摘要并建立唯一约束
│   │       ├── 0004_task_error_code.py        # 为任务保存可展示的错误类别
│   │       └── 0005_documents.py              # 文档、片段、向量及 GIN 索引
│   └── tests/
│       ├── test_evidence_quality.py           # 事实引用、补搜主题与审核返工
│       ├── test_search_quality.py             # 来源归属、页面分级、相关性与检索范围
│       ├── test_context.py                    # 验证上下文预算、历史裁剪和摘要处理
│       ├── test_evaluations.py                # 验证题集、回放、用量计分、续跑和基线
│       ├── test_fixtures_v2.py                # 验证资料采集、校验与异常题重采
│       ├── test_web_search.py                 # 验证定向搜索、去重、分级和本地匹配
│       ├── test_embeddings.py                 # 验证嵌入维度配置与语义记忆兼容逻辑
│       ├── test_foundation.py                 # 验证基础配置和基础组件
│       ├── test_full_workflow.py              # 模拟搜索和模型，验收会话、研究、报告、导出和删除全流程
│       ├── test_intent_routing.py             # 验证普通聊天、追问、研究和澄清的意图路由
│       ├── test_knowledge.py                  # 检索、文档隔离、模型配置和证据评分
│       ├── test_report_api.py                 # 验证报告查询接口
│       ├── test_report_export.py              # 验证 Markdown、PDF、DOCX 报告导出
│       ├── test_research_graph.py             # 验证 LangGraph 研究协作及审核返工流程
│       ├── test_retry.py                      # 验证暂时故障分类、自动重试次数和手动重试保护
│       ├── test_structured_output.py          # 验证模式选择、自动降级、缓存和请求参数
│       ├── test_session_deletion.py           # 验证会话删除及关联数据清理
│       ├── test_summary.py                    # 验证摘要创建、增量更新和无新消息时复用当前摘要
│       └── test_task_management.py            # 验证取消、错误分类和系统状态接口
└── frontend/
    ├── README.md                              # 前端本地访问说明及直接打开 HTML 的限制
    ├── index.html                             # 工作台页面结构和浏览器加载入口
    ├── documents.js                           # 文档上传、轮询、选择和删除
    ├── main.js                                # 会话、消息、任务进度、报告展示及导出交互
    ├── nginx.conf                             # 提供静态页面并将 /api 请求代理到 FastAPI
    ├── styles.css                             # 工作台样式、响应式布局和思考/任务状态动画
    └── vendor/
        ├── dompurify-LICENSE.txt              # DOMPurify 第三方库许可文本
        ├── marked-LICENSE.md                  # Marked 第三方库许可文本
        ├── marked.min.js                      # 浏览器端 Markdown 渲染库
        └── purify.min.js                      # 清理 Markdown 渲染结果中的不安全 HTML
```

</details>
