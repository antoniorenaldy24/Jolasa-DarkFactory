#!/usr/bin/env python3
"""V1.3.6 B3 T9 (K9.2-K9.4): Deterministic offline/live A/B harness for gate-verifier models.

Hard invariants:
  - Python 3.10.12 compatible, stdlib + local repo modules only.
  - NEVER modifies host/opencode/**, mandates/**, or FREEZE.md (K9.4).
  - API key is sent ONLY in the Authorization header; never printed or written to any report.
  - Hard spend cap `--max-usd` (default 0.60): checks `spent + worst_case(request) > cap`
    BEFORE every live request and halts with status `CAPPED` (spent <= cap).
  - Live mode requires `--runs >= 3`; `--mock` allows any run count and emits byte-identical
    JSON and Markdown across repeated executions.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import statistics
import sys
import time
import urllib.error
import urllib.request
from typing import Any

_HERE = os.path.dirname(os.path.abspath(__file__))
_REPO = os.path.dirname(_HERE)
sys.path[:0] = [os.path.join(_REPO, "bin", "lib")]

from dfturn import secretscan, testlint  # noqa: E402

DEFAULT_BASELINE = "deepseek/deepseek-v4.1-flash-1017"
DEFAULT_BASE_URL = "https://openrouter.ai/api/v1"
DEFAULT_SCENARIOS = os.path.join(_REPO, "tests", "fixtures", "b3", "ab_scenarios.json")
DEFAULT_MAX_USD = 0.60
DEFAULT_MAX_TOKENS = 4096

DEFAULT_PRICING_PER_M: dict[str, tuple[float, float]] = {
    "deepseek/deepseek-v4.1-flash-1017": (0.20, 0.80),
    "moonshotai/kimi-k3.1-pro": (0.60, 2.50),
    "qwen/qwen3.8-27b": (0.15, 0.60),
}
FALLBACK_PRICE_PER_M = (2.00, 8.00)

_SLA_MARKER_RX = re.compile(r"@pytest\.mark\.sla\b")
_CONCURRENT_RX = re.compile(r"\bconcurrent\b")
_ASSERT_SLA_RX = re.compile(r"\bassert_sla\b")
_CODE_FENCE_RX = re.compile(r"```(?:python)?\s*\n(.*?)```", re.DOTALL | re.IGNORECASE)


def worst_case_usd(
    prompt_text: str,
    max_tokens: int,
    price_in_per_m: float,
    price_out_per_m: float,
) -> float:
    est_prompt_tokens = max(1, (len(prompt_text) + 3) // 4)
    return (est_prompt_tokens * price_in_per_m + max_tokens * price_out_per_m) / 1_000_000.0


def extract_python_files(content: str, scenario_id: str) -> dict[str, str]:
    blocks = _CODE_FENCE_RX.findall(content or "")
    src = "\n\n".join(b.strip() for b in blocks if b.strip()) if blocks else (content or "").strip()
    return {f"verification/stage-1/test_{scenario_id}.py": src + "\n"}


def evaluate_run(
    *,
    files: dict[str, str],
    stage: int,
    requires_sla: bool,
    finish_reason: str,
    wall_s: float,
    cost_usd: float = 0.0,
    interface: str = "http",
) -> dict[str, Any]:
    ast_findings = testlint.ast_preflight(files, stage, interface=interface)
    joined = "\n".join(files.values())
    if requires_sla:
        sla_ok = bool(
            _SLA_MARKER_RX.search(joined)
            and _CONCURRENT_RX.search(joined)
            and _ASSERT_SLA_RX.search(joined)
        )
    else:
        sla_ok = True
    no_trunc = (str(finish_reason or "").strip().lower() != "length")
    hard_pass = (len(ast_findings) == 0) and sla_ok and no_trunc
    return {
        "ast_findings": ast_findings,
        "ast_findings_count": len(ast_findings),
        "sla_ok": sla_ok,
        "finish_reason": str(finish_reason or "stop"),
        "no_trunc": no_trunc,
        "hard_pass": hard_pass,
        "wall_s": round(float(wall_s), 4),
        "cost_usd": round(float(cost_usd), 6),
    }


def summarize_model(model_id: str, runs: list[dict[str, Any]]) -> dict[str, Any]:
    total = len(runs)
    ast_clean = sum(1 for r in runs if r["ast_findings_count"] == 0)
    sla_clean = sum(1 for r in runs if r["sla_ok"])
    trunc_count = sum(1 for r in runs if not r["no_trunc"])
    hard_pass_count = sum(1 for r in runs if r["hard_pass"])
    hard_100 = (total > 0) and (hard_pass_count == total)
    med_wall = round(float(statistics.median([r["wall_s"] for r in runs])), 4) if runs else 0.0
    total_cost = round(sum(float(r.get("cost_usd", 0.0)) for r in runs), 6)
    return {
        "model": model_id,
        "runs": total,
        "ast_clean_runs": ast_clean,
        "sla_clean_runs": sla_clean,
        "finish_length_runs": trunc_count,
        "hard_pass_runs": hard_pass_count,
        "hard_100": hard_100,
        "median_wall_s": med_wall,
        "cost_usd": total_cost,
    }


def decide_winner(baseline_id: str, summaries: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """K9.3 deterministic winning rule.
    Candidate wins iff:
      1) On 100% of runs: ast_preflight==0, @pytest.mark.sla + concurrent/assert_sla 100%, finish=length==0; AND
      2) Either baseline violated a hard constraint on >=1 run, OR candidate median_wall_s <= 0.7 * baseline median_wall_s.
    Otherwise baseline is retained.
    """
    base = summaries.get(baseline_id)
    if base is None:
        return {
            "winner": baseline_id,
            "decision": "KEEP_BASELINE",
            "reason": "baseline summary missing",
        }
    eligible: list[tuple[float, str, str]] = []
    for mid in sorted(summaries):
        if mid == baseline_id:
            continue
        cand = summaries[mid]
        if not cand["hard_100"]:
            continue
        if not base["hard_100"]:
            eligible.append((cand["median_wall_s"], mid, "baseline violated hard constraint while candidate passed 100%"))
        elif base["median_wall_s"] > 0 and cand["median_wall_s"] <= 0.7 * base["median_wall_s"]:
            eligible.append((cand["median_wall_s"], mid, "candidate passed 100% and median wall_s <= 0.7x baseline"))
    if not eligible:
        return {
            "winner": baseline_id,
            "decision": "KEEP_BASELINE",
            "reason": "no candidate satisfied K9.3 hard constraints + win threshold",
        }
    eligible.sort(key=lambda x: (x[0], x[1]))
    _w, win_id, why = eligible[0]
    return {
        "winner": win_id,
        "decision": "PROMOTE_CANDIDATE",
        "reason": why,
    }


def render_markdown(report: dict[str, Any]) -> str:
    lines = [
        "# Verifier A/B Report",
        "",
        f"- **Mode:** `{report['mode']}`",
        f"- **Status:** `{report['status']}`",
        f"- **Baseline:** `{report['baseline']}`",
        f"- **Decision:** `{report['verdict']['decision']}` -> `{report['verdict']['winner']}` ({report['verdict']['reason']})",
        f"- **Spend:** `${report['spent_usd']:.6f}` / cap `${report['max_usd']:.2f}`",
        "",
        "| Model | Runs | AST Clean | SLA 100% | finish=length | Hard 100% | Median Wall (s) | Cost (USD) |",
        "|---|---:|---:|---:|---:|---|---:|---:|",
    ]
    for mid in sorted(report["summaries"]):
        s = report["summaries"][mid]
        lines.append(
            f"| `{mid}` | {s['runs']} | {s['ast_clean_runs']}/{s['runs']} | "
            f"{s['sla_clean_runs']}/{s['runs']} | {s['finish_length_runs']} | "
            f"{'PASS' if s['hard_100'] else 'FAIL'} | {s['median_wall_s']:.4f} | {s['cost_usd']:.6f} |"
        )
    lines.append("")
    return "\n".join(lines)


def _call_openrouter(
    *,
    base_url: str,
    api_key: str,
    model: str,
    prompt: str,
    max_tokens: int,
    timeout_s: float = 60.0,
) -> tuple[str, str, float, float | None]:
    url = base_url.rstrip("/") + "/chat/completions"
    payload = json.dumps({
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": max_tokens,
        "temperature": 0.0,
    }).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
    )
    t0 = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        raise RuntimeError(secretscan.redact(f"HTTP {exc.code} from {url}", config=False)) from None
    except Exception as exc:
        raise RuntimeError(secretscan.redact(f"{type(exc).__name__}: {exc}", config=False)) from None
    wall_s = time.monotonic() - t0
    doc = json.loads(raw)
    choices = doc.get("choices") or []
    ch0 = choices[0] if choices else {}
    msg = (ch0.get("message") or {}).get("content") or ""
    finish = str(ch0.get("finish_reason") or "stop")
    usage = doc.get("usage") if isinstance(doc.get("usage"), dict) else {}
    cost = usage.get("cost")
    return msg, finish, wall_s, (float(cost) if isinstance(cost, (int, float)) else None)


def run_mock(mock_path: str, *, baseline: str, max_usd: float) -> dict[str, Any]:
    doc = json.loads(open(mock_path, encoding="utf-8").read())
    eff_base = str(doc.get("baseline") or baseline)
    runs_by_model: dict[str, list[dict[str, Any]]] = {}
    spent = 0.0
    status = "OK"
    for entry in doc.get("runs") or []:
        mid = str(entry["model"])
        scn_id = str(entry.get("scenario_id") or "scn")
        stage = int(entry.get("stage") or 1)
        req_sla = bool(entry.get("requires_sla", False))
        iface = str(entry.get("interface") or "http")
        files = entry.get("files")
        if not isinstance(files, dict):
            files = extract_python_files(str(entry.get("content") or ""), scn_id)
        wc = float(entry.get("worst_case_usd", entry.get("cost_usd", 0.0)))
        if spent + wc > max_usd + 1e-12:
            status = "CAPPED"
            break
        ev = evaluate_run(
            files=files,
            stage=stage,
            requires_sla=req_sla,
            finish_reason=str(entry.get("finish_reason") or "stop"),
            wall_s=float(entry.get("wall_s") or 1.0),
            cost_usd=float(entry.get("cost_usd") or 0.0),
            interface=iface,
        )
        ev["scenario_id"] = scn_id
        spent += float(entry.get("cost_usd") or 0.0)
        runs_by_model.setdefault(mid, []).append(ev)

    summaries = {mid: summarize_model(mid, runs) for mid, runs in sorted(runs_by_model.items())}
    verdict = decide_winner(eff_base, summaries)
    return {
        "schema": "df.b3.ab_verifier_report/1",
        "mode": "mock",
        "status": status,
        "baseline": eff_base,
        "max_usd": round(float(max_usd), 6),
        "spent_usd": round(spent, 6),
        "summaries": summaries,
        "runs": {mid: runs_by_model[mid] for mid in sorted(runs_by_model)},
        "verdict": verdict,
    }


def run_live(
    *,
    scenarios_path: str,
    baseline: str,
    candidates: list[str],
    runs_per_pair: int,
    max_usd: float,
    base_url: str,
    api_key: str,
    max_tokens: int,
    pricing_override: dict[str, tuple[float, float]] | None = None,
) -> dict[str, Any]:
    if runs_per_pair < 3:
        raise ValueError("live mode requires --runs >= 3 per (candidate, scenario)")
    scn_doc = json.loads(open(scenarios_path, encoding="utf-8").read())
    scenarios = list(scn_doc.get("scenarios") or [])
    models = list(dict.fromkeys([baseline, *candidates]))
    pricing = dict(DEFAULT_PRICING_PER_M)
    if pricing_override:
        pricing.update(pricing_override)

    runs_by_model: dict[str, list[dict[str, Any]]] = {m: [] for m in models}
    spent = 0.0
    status = "OK"

    for mid in models:
        pin, pout = pricing.get(mid, FALLBACK_PRICE_PER_M)
        for scn in scenarios:
            prompt = str(scn["prompt"])
            stage = int(scn.get("stage") or 1)
            req_sla = bool(scn.get("requires_sla", False))
            iface = str(scn.get("interface") or "http")
            scn_id = str(scn["id"])
            for _r in range(runs_per_pair):
                wc = worst_case_usd(prompt, max_tokens, pin, pout)
                if spent + wc > max_usd + 1e-12:
                    status = "CAPPED"
                    break
                content, finish, wall_s, api_cost = _call_openrouter(
                    base_url=base_url,
                    api_key=api_key,
                    model=mid,
                    prompt=prompt,
                    max_tokens=max_tokens,
                )
                actual_cost = api_cost if api_cost is not None else wc
                spent += actual_cost
                files = extract_python_files(content, scn_id)
                ev = evaluate_run(
                    files=files,
                    stage=stage,
                    requires_sla=req_sla,
                    finish_reason=finish,
                    wall_s=wall_s,
                    cost_usd=actual_cost,
                    interface=iface,
                )
                ev["scenario_id"] = scn_id
                runs_by_model[mid].append(ev)
            if status == "CAPPED":
                break
        if status == "CAPPED":
            break

    summaries = {mid: summarize_model(mid, runs) for mid, runs in sorted(runs_by_model.items())}
    verdict = decide_winner(baseline, summaries)
    return {
        "schema": "df.b3.ab_verifier_report/1",
        "mode": "live",
        "status": status,
        "baseline": baseline,
        "max_usd": round(float(max_usd), 6),
        "spent_usd": round(spent, 6),
        "summaries": summaries,
        "runs": {mid: runs_by_model[mid] for mid in sorted(runs_by_model)},
        "verdict": verdict,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Deterministic offline/live A/B verifier harness (T9)")
    ap.add_argument("--mock", default="", help="Path to mock run fixture JSON ($0 deterministic)")
    ap.add_argument("--scenarios", default=DEFAULT_SCENARIOS, help="Scenarios JSON path")
    ap.add_argument("--baseline", default=DEFAULT_BASELINE, help="Baseline model id")
    ap.add_argument("--candidate", action="append", default=[], help="Candidate model id (repeatable)")
    ap.add_argument("--runs", type=int, default=3, help="Runs per (model, scenario); live requires >= 3")
    ap.add_argument("--max-usd", type=float, default=DEFAULT_MAX_USD, help="Hard spend cap in USD")
    ap.add_argument("--base-url", default=DEFAULT_BASE_URL, help="OpenRouter API base URL")
    ap.add_argument("--max-tokens", type=int, default=DEFAULT_MAX_TOKENS, help="Max completion tokens")
    ap.add_argument("--api-key-env", default="OPENROUTER_API_KEY", help="Env var holding API key")
    ap.add_argument("--out-json", default="", help="Write JSON report here")
    ap.add_argument("--out-md", default="", help="Write Markdown report here")
    args = ap.parse_args(argv)

    if args.mock:
        report = run_mock(args.mock, baseline=args.baseline, max_usd=args.max_usd)
    else:
        if args.runs < 3:
            print("ERROR: live mode requires --runs >= 3 (use --mock for <3 runs)", file=sys.stderr)
            return 2
        api_key = (os.environ.get(args.api_key_env) or "").strip()
        if not api_key:
            print(f"ERROR: missing API key in env {args.api_key_env}", file=sys.stderr)
            return 2
        report = run_live(
            scenarios_path=args.scenarios,
            baseline=args.baseline,
            candidates=args.candidate,
            runs_per_pair=args.runs,
            max_usd=args.max_usd,
            base_url=args.base_url,
            api_key=api_key,
            max_tokens=args.max_tokens,
        )

    json_text = json.dumps(report, indent=2, sort_keys=True) + "\n"
    md_text = render_markdown(report)
    if args.out_json:
        with open(args.out_json, "w", encoding="utf-8", newline="\n") as f:
            f.write(json_text)
    if args.out_md:
        with open(args.out_md, "w", encoding="utf-8", newline="\n") as f:
            f.write(md_text)
    print(f"AB_VERIFIER: status={report['status']} decision={report['verdict']['decision']} winner={report['verdict']['winner']} spent=${report['spent_usd']:.6f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
