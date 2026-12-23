"""语义记忆和资料库共享模型配置，批量调用保留实际计费信息。"""

from langchain_openai import OpenAIEmbeddings

from backend.app.domain.models import EMBEDDING_DIMENSIONS


def configuration_error(settings) -> str | None:
    if not (
        settings.embedding_api_key and settings.embedding_base_url and settings.embedding_model
    ):
        return "请配置 EMBEDDING_API_KEY、EMBEDDING_BASE_URL 和 EMBEDDING_MODEL"
    if settings.embedding_dimensions != EMBEDDING_DIMENSIONS:
        return f"嵌入维度配置不匹配，请设置 EMBEDDING_DIMENSIONS={EMBEDDING_DIMENSIONS}"
    return None


def client(settings, factory=OpenAIEmbeddings):
    # 缺项时先退出，避免 SDK 自动读取聊天模型的环境变量。
    if error := configuration_error(settings):
        raise ValueError(error)
    return factory(
        api_key=settings.embedding_api_key,
        base_url=settings.embedding_base_url,
        model=settings.embedding_model,
        dimensions=EMBEDDING_DIMENSIONS,
        check_embedding_ctx_length=False,
        request_timeout=45,
        max_retries=1,
    )


async def embed(settings, texts):
    model = client(settings)
    vectors = []
    total = 0
    for i in range(0, len(texts), 10):
        batch = texts[i : i + 10]
        response = await model.async_client.create(
            input=batch,
            model=settings.embedding_model,
            dimensions=EMBEDDING_DIMENSIONS,
            encoding_format="float",
        )
        data = sorted(response.data, key=lambda x: x.index)
        if [v.index for v in data] != list(range(len(batch))) or any(
            len(v.embedding) != EMBEDDING_DIMENSIONS for v in data
        ):
            raise ValueError("向量数量或维度异常")
        vectors.extend(v.embedding for v in data)
        tokens = getattr(response.usage, "total_tokens", None)
        total = total + tokens if total is not None and tokens is not None else None
    return vectors, total
