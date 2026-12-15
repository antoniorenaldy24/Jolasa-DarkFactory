"""Shared scrubbed child environment builders for host/airgap subprocesses."""
from __future__ import annotations

from typing import Mapping

from dfturn import secretscan


def airgap_env(environ: Mapping[str, str], cfg: dict | None) -> dict[str, str]:
    """Build a secret-scrubbed environment for airgap.sh subprocesses.

    1. Strip credential-named variables (`secretscan.without_secret_names`).
    2. Strip `OPENCODE_SERVER_PASSWORD`.
    3. Set `DF_HEALTH_REQUIRE_STATUS_OK="1"` iff `cfg["health_require_status_ok"] is True`;
       otherwise remove it (ignoring any inherited env value).
    """
    env = secretscan.without_secret_names(dict(environ))
    env.pop("OPENCODE_SERVER_PASSWORD", None)
    if isinstance(cfg, dict) and cfg.get("health_require_status_ok") is True:
        env["DF_HEALTH_REQUIRE_STATUS_OK"] = "1"
    else:
        env.pop("DF_HEALTH_REQUIRE_STATUS_OK", None)
    return env
