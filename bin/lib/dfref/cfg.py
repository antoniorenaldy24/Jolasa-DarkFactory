"""Shared config-driven integer reader for host/config.json (Python 3.10+, stdlib only)."""
from __future__ import annotations

CONFIG_RULES: dict[str, tuple[int, int, int]] = {
    "max_reqs_per_wo": (6, 1, 12),
    "run_max_output_chars": (3900, 3900, 16000),
    "bench_timeout_s": (1800, 60, 3600),
    "bench_seeds": (3, 3, 16),
    "score_opt_cap": (3, 0, 5),
}


def cfg_int(cfg: object, key: str) -> int:
    """Return bounded integer value from config dict, or default on missing/invalid/bool."""
    default, lo, hi = CONFIG_RULES[key]
    v = cfg.get(key, default) if isinstance(cfg, dict) else default
    if isinstance(v, bool) or not isinstance(v, int) or not (lo <= v <= hi):
        return default
    return v
