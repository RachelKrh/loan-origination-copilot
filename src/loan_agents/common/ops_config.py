"""Operating thresholds and rates from config/operations.yaml (one source for engine, logs and workbench)."""
from __future__ import annotations

from functools import lru_cache

import yaml

from loan_agents.common.settings import CONFIG_DIR


@lru_cache
def operations() -> dict:
    return yaml.safe_load((CONFIG_DIR / "operations.yaml").read_text())


def confidence_threshold() -> float:
    return float(operations()["confidence_threshold"])


def cost_inr(tokens: int) -> float:
    return round((tokens or 0) / 1000 * float(operations()["cost_per_1k_tokens_inr"]), 4)
