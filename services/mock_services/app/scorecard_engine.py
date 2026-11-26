"""Config-driven scoring engine for the mock risk scorecard.

All numbers (base score, bands, rules, input ranges, reason codes, forbidden fields) live in
scorecard_rules.json. This module only loads and validates that file and applies its rules.
Set SCORECARD_RULES_PATH to use a different file. Stateless: nothing is stored.

points = (clamp(value, input_min, input_max) - pivot) * slope, then clamp(points, min_points, max_points).
"""
import json
import math
import os
import threading
from pathlib import Path
from typing import Any, Callable

DEFAULT_PATH = Path(__file__).parent / "scorecard_rules.json"


class ConfigError(ValueError):
    """The rules file is missing, unreadable or inconsistent."""


def _ratio(num: float, den: float) -> float:
    return num / den if den else 0.0


# Features computed from the inputs. The formulas are code; rules in the file refer to them by name.
DERIVED: dict[str, tuple[tuple[str, ...], Callable[[dict], float]]] = {
    "balance_to_request_ratio": (("avg_balance_12m", "requested_amount"),
                                 lambda f: _ratio(max(f["avg_balance_12m"], 0), f["requested_amount"])),
    "exposure_pct": (("requested_amount", "annual_bank_credits"),
                     lambda f: _ratio(f["requested_amount"], f["annual_bank_credits"]) * 100),
}

_lock = threading.Lock()
_current: dict | None = None
_current_path: str | None = None


def _num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def validate_config(cfg: Any) -> list[str]:
    """Return a list of problems, empty if the file is usable."""
    e: list[str] = []
    if not isinstance(cfg, dict):
        return ["top level must be a JSON object"]
    for k in ("version", "base_score", "score_min", "score_max", "bands", "reason_codes", "inputs", "rules", "forbidden_fields"):
        if k not in cfg:
            e.append(f"missing '{k}'")
    if e:
        return e
    if not isinstance(cfg["version"], str) or not cfg["version"].strip():
        e.append("'version' must be a non-empty string")
    for k in ("base_score", "score_min", "score_max"):
        if not _num(cfg[k]):
            e.append(f"'{k}' must be a number")
    if not e and cfg["score_min"] >= cfg["score_max"]:
        e.append("'score_min' must be below 'score_max'")

    bands = cfg["bands"]
    if not isinstance(bands, list) or not bands:
        e.append("'bands' must be a non-empty list")
    else:
        for i, b in enumerate(bands):
            if not (isinstance(b, dict) and isinstance(b.get("name"), str) and _num(b.get("min_score"))):
                e.append(f"bands[{i}] needs a text 'name' and a numeric 'min_score'")
        if not e and min(b["min_score"] for b in bands) > cfg["score_min"]:
            e.append("the lowest band's 'min_score' must be at or below 'score_min' so every score has a band")

    rc = cfg["reason_codes"]
    if not (isinstance(rc, dict) and _num(rc.get("max_reasons")) and _num(rc.get("min_points_lost"))
            and rc["max_reasons"] >= 0 and rc["min_points_lost"] >= 0):
        e.append("'reason_codes' needs non-negative numeric 'max_reasons' and 'min_points_lost'")

    inputs = cfg["inputs"]
    if not isinstance(inputs, dict) or not inputs:
        e.append("'inputs' must be a non-empty object")
        inputs = {}
    for name, spec in inputs.items():
        if not isinstance(spec, dict) or spec.get("type") not in ("int", "float"):
            e.append(f"inputs.{name}.type must be 'int' or 'float'")
            continue
        for lim in ("min", "max"):
            if lim in spec and not _num(spec[lim]):
                e.append(f"inputs.{name}.{lim} must be a number")
        if _num(spec.get("min")) and _num(spec.get("max")) and spec["min"] > spec["max"]:
            e.append(f"inputs.{name}: min is above max")

    for name in cfg.get("derived_features", {}):
        if name not in DERIVED:
            e.append(f"derived feature '{name}' is not supported by the engine (supported: {', '.join(DERIVED)})")

    rules = cfg["rules"]
    if not isinstance(rules, list) or not rules:
        e.append("'rules' must be a non-empty list")
        rules = []
    seen = set()
    for i, r in enumerate(rules):
        where = f"rules[{i}]"
        if not isinstance(r, dict):
            e.append(f"{where} must be an object")
            continue
        key = r.get("key")
        if not isinstance(key, str) or not key:
            e.append(f"{where} needs a text 'key'")
        elif key in seen:
            e.append(f"{where}: duplicate key '{key}'")
        seen.add(key)
        feat = r.get("feature")
        if feat in DERIVED:
            for src in DERIVED[feat][0]:
                if src not in inputs:
                    e.append(f"{where}: derived feature '{feat}' needs input '{src}'")
        elif feat not in inputs:
            e.append(f"{where}: unknown feature '{feat}'")
        for k in ("pivot", "slope"):
            if not _num(r.get(k)):
                e.append(f"{where}.{k} must be a number")
        for k in ("input_min", "input_max", "min_points", "max_points"):
            if k in r and not _num(r[k]):
                e.append(f"{where}.{k} must be a number")
        if _num(r.get("input_min")) and _num(r.get("input_max")) and r["input_min"] > r["input_max"]:
            e.append(f"{where}: input_min is above input_max")
        if _num(r.get("min_points")) and _num(r.get("max_points")) and r["min_points"] > r["max_points"]:
            e.append(f"{where}: min_points is above max_points")
        for k in ("reason_code", "reason_text"):
            if not isinstance(r.get(k), str) or not r[k].strip():
                e.append(f"{where}.{k} must be non-empty text")

    ff = cfg["forbidden_fields"]
    if not (isinstance(ff, list) and all(isinstance(x, str) for x in ff)):
        e.append("'forbidden_fields' must be a list of text values")
    return e


def load(path: str | Path | None = None) -> dict:
    """Read, validate and activate the rules file. Raises ConfigError and keeps the old rules if it is bad."""
    global _current, _current_path
    p = Path(path or os.environ.get("SCORECARD_RULES_PATH") or DEFAULT_PATH)
    try:
        cfg = json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ConfigError(f"rules file not found: {p}") from None
    except json.JSONDecodeError as ex:
        raise ConfigError(f"rules file is not valid JSON: {ex}") from None
    problems = validate_config(cfg)
    if problems:
        raise ConfigError("; ".join(problems))
    cfg["bands"] = sorted(cfg["bands"], key=lambda b: b["min_score"], reverse=True)
    with _lock:
        _current, _current_path = cfg, str(p)
    return cfg


def current() -> dict:
    if _current is None:
        load()
    return _current  # type: ignore[return-value]


def current_path() -> str:
    current()
    return _current_path or ""


def validate_features(cfg: dict, features: Any) -> tuple[dict, list[dict]]:
    """Check the request's features against the rules file. Returns (clean values, errors)."""
    errors: list[dict] = []
    if not isinstance(features, dict):
        return {}, [{"field": "features", "error": "must be an object"}]
    forbidden = {x.lower() for x in cfg["forbidden_fields"]}
    inputs = cfg["inputs"]
    for k in features:
        if str(k).lower() in forbidden:
            errors.append({"field": k, "error": "protected attribute or proxy field not allowed in scorecard input"})
        elif k not in inputs:
            errors.append({"field": k, "error": "unknown field"})
    clean: dict[str, float] = {}
    for name, spec in inputs.items():
        if name not in features:
            errors.append({"field": name, "error": "missing"})
            continue
        v = features[name]
        if not _num(v):
            errors.append({"field": name, "error": "must be a number"})
            continue
        if spec["type"] == "int" and not float(v).is_integer():
            errors.append({"field": name, "error": "must be a whole number"})
            continue
        if "min" in spec and v < spec["min"]:
            errors.append({"field": name, "error": f"must be at least {spec['min']}"})
            continue
        if "max" in spec and v > spec["max"]:
            errors.append({"field": name, "error": f"must be at most {spec['max']}"})
            continue
        clean[name] = int(v) if spec["type"] == "int" else float(v)
    return clean, errors


def score(cfg: dict, features: dict) -> dict:
    """Apply the rules. Returns score, band, reason codes and the points each rule added or took."""
    feats: dict[str, float] = dict(features)
    parts: dict[str, float] = {}
    for r in cfg["rules"]:
        name = r["feature"]
        if name not in feats:
            feats[name] = DERIVED[name][1](features)
        v = feats[name]
        if "input_min" in r:
            v = max(r["input_min"], v)
        if "input_max" in r:
            v = min(r["input_max"], v)
        p = (v - r["pivot"]) * r["slope"]
        if "min_points" in r:
            p = max(r["min_points"], p)
        if "max_points" in r:
            p = min(r["max_points"], p)
        parts[r["key"]] = p
    total = max(cfg["score_min"], min(cfg["score_max"], cfg["base_score"] + sum(parts.values())))
    value = int(total + 0.5)
    band = next(b["name"] for b in cfg["bands"] if value >= b["min_score"])
    by_key = {r["key"]: r for r in cfg["rules"]}
    rc = cfg["reason_codes"]
    lowering = sorted((k for k, p in parts.items() if p < -rc["min_points_lost"]), key=lambda k: parts[k])
    return {
        "score": value,
        "band": band,
        "reason_codes": [
            {"code": by_key[k]["reason_code"], "text": by_key[k]["reason_text"], "points": round(parts[k], 1)}
            for k in lowering[: int(rc["max_reasons"])]
        ],
        "contributions": {k: round(p, 1) for k, p in parts.items()},
    }
