"""Estimated inference cost from token counts. Prices come from config/extraction/pricing.yaml and are
estimates: verify them against the AWS price list. An unknown model gets no estimate rather than a guess."""

from decimal import Decimal
from functools import lru_cache

import yaml

from app.core.config import get_settings


@lru_cache
def _prices() -> dict[str, dict[str, Decimal]]:
    path = get_settings().config_dir / "extraction" / "pricing.yaml"
    if not path.is_file():
        return {}
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return {m: {k: Decimal(str(v)) for k, v in p.items()} for m, p in (raw.get("models") or {}).items()}


def estimate_cost(model_id: str, input_tokens: int, output_tokens: int, is_mock: bool = False) -> tuple[Decimal | None, str]:
    """Return (usd, note). Mock and deterministic runs cost nothing."""
    if is_mock:
        return Decimal(0), "mock provider: no inference cost"
    p = _prices().get(model_id)
    if p is None:
        return None, f"no price configured for {model_id}"
    usd = (Decimal(input_tokens) * p["input"] + Decimal(output_tokens) * p["output"]) / Decimal(1_000_000)
    return usd.quantize(Decimal("0.000001")), "estimate from config/extraction/pricing.yaml"
