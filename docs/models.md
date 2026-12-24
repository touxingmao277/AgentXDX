# 模型配置与费用估算

返回[快速启动](../README.md#快速启动) · [研究评测](evaluation.md) · [检索评测](retrieval.md#手动评测检索效果)

## 连接配置

完整配置见 [.env.example](../.env.example)。下面仅列出模型与搜索服务的示例。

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
```

**三组配置互相独立。** 即使基础地址相同，也要分别填入对应的密钥。嵌入模型必须支持 1024 维。仅用会话资料时可留空 Tavily 密钥。使用其他地域或业务空间专属域名时，按实际服务商和地域配置地址、密钥及[模型价格](#模型价格与费用估算)。

旧版升级时，确认已补填 `EMBEDDING_API_KEY` 和 `EMBEDDING_BASE_URL`。只填聊天密钥会导致文档无法向量化，普通聊天仍可以使用会话历史与摘要。如果终端需要临时覆盖项目里已成对配置的地址和密钥，请同时设置该模型的两项环境变量。

## 聊天模型的结构化输出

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

## 模型价格与费用估算

两套评测都按模型全名读取 [evals/pricing.json](../evals/pricing.json)。单价统一为**人民币元 / 百万 Token**，下表是仓库中阿里云百炼华北 2（北京）的估算配置。`.env` 只需要配置模型和连接信息，无需填写价格。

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
