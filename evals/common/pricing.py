"""研究和检索评测共用的模型单价校验。"""

import math

from evals.common import storage


def price_for(model):
    price = storage.read(storage.ROOT / "pricing.json").get(model)
    if price is None:
        return None
    tiers = price.get("tiers", [])
    if not isinstance(tiers, list) or not all(isinstance(tier, dict) for tier in tiers):
        raise ValueError("tiers 应为价格档位列表")
    previous = 0
    for tier in tiers:
        cutoff = tier.get("above_input_tokens")
        if type(cutoff) is not int or cutoff <= previous:
            raise ValueError("above_input_tokens 必须为严格递增的正整数")
        previous = cutoff
    for rates in [price, *tiers]:
        for key in ("input_per_million", "output_per_million", "cached_input_per_million"):
            if key == "cached_input_per_million" and key not in rates:
                continue
            value = rates.get(key)
            if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
                raise ValueError(f"无效价格 {key}")
    if not isinstance(price.get("currency"), str) or not price["currency"].strip():
        raise ValueError("请填写价格币种 currency")
    return price
