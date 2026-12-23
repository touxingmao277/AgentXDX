import httpx


def configuration_error(settings) -> str | None:
    if not (settings.rerank_api_key and settings.rerank_url and settings.rerank_model):
        return "请配置 RERANK_API_KEY、RERANK_URL 和 RERANK_MODEL"
    return None


async def rerank(settings, query, documents):
    if error := configuration_error(settings):
        raise ValueError(error)
    url = settings.rerank_url
    key = settings.rerank_api_key
    inputs = {"query": query, "documents": documents}
    params = {"top_n": len(documents), "return_documents": False}
    body = {"model": settings.rerank_model}
    if url.endswith("/text-rerank"):
        body.update(input=inputs, parameters=params)
    else:
        body.update(**inputs, **params)
    async with httpx.AsyncClient(timeout=25) as client:
        response = await client.post(url, json=body, headers={"Authorization": f"Bearer {key}"})
        response.raise_for_status()
        data = response.json()
    results = data.get("output", data)["results"]
    scores = {row["index"]: float(row["relevance_score"]) for row in results}
    if set(scores) != set(range(len(documents))) or not all(0 <= s <= 1 for s in scores.values()):
        raise ValueError("重排结果不完整")
    return scores, data.get("usage", {}).get("total_tokens")
