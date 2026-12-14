#!/usr/bin/env python3
"""V1.3.4 ADR-009: single source of truth for multi-model profile validation and inspection.
Runs on system Python 3.10+ with stdlib only."""
import argparse
import json
import os
import re
import sys

SEATS = ("lead-architect", "core-builder", "gate-verifier", "craft-reviewer")
CONFIG_LOCAL_KEYS = frozenset({"kickoff_roots"})
REQUIRED_READ_DENIES = (
    "/var/factory/**",
    "/opt/darkfactory/**",
    "host/**",
    "ADR-008-PARADIGM-S.md",
    "ADR-009-MULTI-MODEL-PROFILES.md",
)
BUILDER_EXTRA_DENIES = (
    "verification/**",
    "review/stage-*/receipts/**",
    "review/stage-*/state.json",
    "review/stage-*/release-check.json",
    ".git/**",
)
MODEL_ID_RX = re.compile(r"^[a-z0-9][a-z0-9._-]*/[a-z0-9][a-z0-9._-]*$")


def active_profile_name(host_root: str) -> str:
    p = os.path.join(host_root, "opencode", "ACTIVE")
    return open(p, encoding="utf-8").read().strip()


def profile_dir(host_root: str, name: str | None = None) -> str:
    pname = name or active_profile_name(host_root)
    return os.path.join(host_root, "opencode", "profiles", pname)


def load_profile(host_root: str, name: str | None = None) -> dict:
    pdir = profile_dir(host_root, name)
    return json.load(open(os.path.join(pdir, "profile.json"), encoding="utf-8"))


def seat_model_from_cfg(cfg: dict) -> tuple[str, str]:
    raw = str(cfg.get("model") or "").strip()
    if "/" not in raw:
        raise ValueError(f"invalid model field: {raw!r}")
    prov, model_id = raw.split("/", 1)
    if not prov or ":" in model_id or not MODEL_ID_RX.fullmatch(model_id):
        raise ValueError(f"invalid model id in {raw!r} (colon suffixes like :exacto are forbidden)")
    return prov, model_id


def expected_mandate_header(seat_spec: dict) -> list[str]:
    return [
        "Harness: OpenCode",
        f"Model: {seat_spec['model']}",
        f"Effort: {seat_spec.get('effort', 'default')}",
    ]


def validate_seat_config(seat: str, cfg: dict, seat_spec: dict | None = None) -> list[str]:
    errs: list[str] = []
    try:
        prov, model_id = seat_model_from_cfg(cfg)
    except ValueError as exc:
        return [f"{seat}: {exc}"]

    pinned = f"{prov}/{model_id}"
    if cfg.get("small_model") != pinned:
        errs.append(f"{seat}: small_model must equal model ({pinned})")

    if seat_spec is not None:
        want_prov = seat_spec.get("provider", "openrouter")
        want_model = seat_spec.get("model", "")
        if prov != want_prov or model_id != want_model:
            errs.append(f"{seat}: config model {pinned} != profile {want_prov}/{want_model}")

    entry = (((cfg.get("provider") or {}).get(prov) or {}).get("models") or {}).get(model_id)
    if not isinstance(entry, dict):
        errs.append(f"{seat}: provider.{prov}.models.{model_id} missing")
    else:
        extra = sorted(set(entry) - {"cost", "limit", "options"})
        if extra:
            errs.append(f"{seat}: model entry has disallowed keys {extra} (only cost, limit, options)")
        lim = entry.get("limit") or {}
        if not (isinstance(lim.get("context"), int) and lim["context"] >= 131072
                and isinstance(lim.get("output"), int) and lim["output"] >= 8192):
            errs.append(f"{seat}: limit must pair integer context (>=131072) and output (>=8192)")

        routing = (seat_spec or {}).get("routing")
        if routing == "open-weight":
            opts = entry.get("options")
            if not isinstance(opts, dict) or sorted(opts) != ["provider"]:
                errs.append(f"{seat}: open-weight seat options must hold only provider")
            else:
                p_opt = opts.get("provider") or {}
                order = p_opt.get("order") or []
                if not isinstance(order, list) or not order or not all(isinstance(x, str) and x for x in order):
                    errs.append(f"{seat}: open-weight seat must pin non-empty provider.order")
                if p_opt.get("allow_fallbacks") is not False:
                    errs.append(f"{seat}: open-weight seat must set allow_fallbacks: false")
                if "quantizations" in p_opt:
                    errs.append(f"{seat}: omit quantizations filter (Fireworks reports unknown)")
                if seat_spec and seat_spec.get("order") and order != seat_spec["order"]:
                    errs.append(f"{seat}: provider.order {order} != profile {seat_spec['order']}")
        elif routing == "proprietary":
            if "options" in entry:
                errs.append(f"{seat}: proprietary seat must omit options so OpenRouter sticky caching stays active")
        elif "options" in entry:
            opts = entry.get("options") or {}
            if sorted(opts) != ["provider"]:
                errs.append(f"{seat}: model options must hold only provider")

    perm = cfg.get("permission") or {}
    reads = perm.get("read") or {}
    for denied in REQUIRED_READ_DENIES:
        if reads.get(denied) != "deny":
            errs.append(f"{seat}: read permission must deny {denied}")
    if seat == "core-builder":
        for denied in BUILDER_EXTRA_DENIES:
            if reads.get(denied) != "deny":
                errs.append(f"{seat}: core-builder read permission must deny {denied}")
    ext = perm.get("external_directory") or {}
    want_ext = {"*": "deny", f"/tmp/df-{seat}/**": "allow"}
    if ext != want_ext:
        errs.append(f"{seat}: external_directory must be {want_ext} (got {ext})")
    return errs


def validate_profile_dir(pdir: str, *, cfg_dir: str | None = None) -> list[str]:
    errs: list[str] = []
    prof_path = os.path.join(pdir, "profile.json")
    try:
        prof = json.load(open(prof_path, encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return [f"profile.json: {exc}"]
    if not isinstance(prof.get("name"), str) or not prof["name"]:
        errs.append("profile.json: name missing")
    seats_map = prof.get("seats")
    if not isinstance(seats_map, dict) or sorted(seats_map) != sorted(SEATS):
        return errs + [f"profile.json: seats must define exactly {list(SEATS)}"]
    cdir = cfg_dir or pdir
    for seat in SEATS:
        spec = seats_map[seat]
        if spec.get("routing") not in ("open-weight", "proprietary"):
            errs.append(f"profile.json: {seat}.routing must be open-weight or proprietary")
        elif spec["routing"] == "open-weight":
            ord_list = spec.get("order")
            if not isinstance(ord_list, list) or not ord_list or not all(isinstance(x, str) and x for x in ord_list):
                errs.append(f"profile.json: {seat}.order must be a non-empty list of provider names")
        cpath = os.path.join(cdir, f"opencode-{seat}.json")
        try:
            cfg = json.load(open(cpath, encoding="utf-8"))
        except (OSError, ValueError) as exc:
            errs.append(f"{seat}: cannot read {cpath}: {exc}")
            continue
        errs.extend(validate_seat_config(seat, cfg, spec))
    return errs


def validate_profile(host_root: str, name: str | None = None) -> list[str]:
    return validate_profile_dir(profile_dir(host_root, name))


def config_drift(template: dict, installed: dict) -> list[str]:
    """Return non-local config keys where installed differs from template (A2-5.9)."""
    diffs: list[str] = []
    for key, tval in template.items():
        if key in CONFIG_LOCAL_KEYS:
            continue
        if key not in installed:
            diffs.append(f"config.json: missing non-local key {key!r} (run host/install.sh --sync-config)")
        elif installed[key] != tval:
            diffs.append(
                f"config.json: drift on {key!r} (installed={installed[key]!r} != template={tval!r}; run host/install.sh --sync-config)"
            )
    return diffs


def validate_installed_host(host_dir: str, *, template_config_path: str | None = None) -> list[str]:
    errs = validate_profile_dir(host_dir, cfg_dir=host_dir)
    try:
        conf = json.load(open(os.path.join(host_dir, "config.json"), encoding="utf-8"))
        if not (isinstance(conf.get("turn_budget_s"), int) and conf["turn_budget_s"] > 0):
            errs.append("config.json: turn_budget_s must be a positive integer")
        if not isinstance(conf.get("craft_review_enabled"), bool):
            errs.append("config.json: craft_review_enabled must be true or false")
        if "allow_build_net" in conf and not isinstance(conf.get("allow_build_net"), bool):
            errs.append("config.json: allow_build_net must be true or false")
        if conf.get("allow_skip_preflight") is not False:
            errs.append("config.json: allow_skip_preflight must be strictly false")
        pb = conf.get("preflight_budget_s")
        if not isinstance(pb, (int, float)) or isinstance(pb, bool) or pb < 45:
            errs.append("config.json: preflight_budget_s must be present and >= 45")
        caps = conf.get("reinject_cap") or {}
        if sorted(caps) != sorted(SEATS) or not all(isinstance(v, int) and v > 0 for v in caps.values()):
            errs.append("config.json: reinject_cap needs a positive integer for every seat")
        if not (isinstance(conf.get("defer_cap"), int) and conf["defer_cap"] > 0):
            errs.append("config.json: defer_cap must be a positive integer")
        roots = conf.get("kickoff_roots")
        if roots is not None and not (isinstance(roots, list) and all(isinstance(r, str) and os.path.isabs(r) for r in roots)):
            errs.append("config.json: kickoff_roots must be a list of absolute paths")
        if template_config_path and os.path.isfile(template_config_path):
            tmpl = json.load(open(template_config_path, encoding="utf-8"))
            errs.extend(config_drift(tmpl, conf))
    except (OSError, ValueError) as exc:
        errs.append(f"config.json: {exc}")
    return errs


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Validate or inspect JOLASA multi-model profiles")
    ap.add_argument("--host-root", default=os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "host"))
    ap.add_argument("--validate-profile", metavar="NAME")
    ap.add_argument("--validate-installed", metavar="DIR")
    ap.add_argument("--template-config", metavar="PATH")
    ap.add_argument("--seat-model", metavar="JSON_PATH")
    ap.add_argument("--mandate-headers", metavar="REPO_DIR", help="Check repo mandates/*.md lines 1-3 against --profile-dir or --host-root ACTIVE")
    ap.add_argument("--profile-dir", metavar="DIR")
    args = ap.parse_args(argv)

    if args.seat_model:
        cfg = json.load(open(args.seat_model, encoding="utf-8"))
        prov, mid = seat_model_from_cfg(cfg)
        print(f"{prov} {mid}")
        return 0
    if args.validate_profile:
        errs = validate_profile(args.host_root, args.validate_profile)
        for e in errs:
            print(e)
        return 1 if errs else 0
    if args.validate_installed:
        errs = validate_installed_host(args.validate_installed, template_config_path=args.template_config)
        for e in errs:
            print(e)
        return 1 if errs else 0
    if args.mandate_headers:
        pdir = args.profile_dir or profile_dir(args.host_root)
        prof = json.load(open(os.path.join(pdir, "profile.json"), encoding="utf-8"))
        bad = []
        for seat in SEATS:
            mp = os.path.join(args.mandate_headers, "mandates", f"{seat}.md")
            want = expected_mandate_header(prof["seats"][seat])
            got = open(mp, encoding="utf-8").read().splitlines()[:3]
            if got != want:
                bad.append(f"{seat}.md (got={got} want={want})")
        for b in bad:
            print(b)
        return 1 if bad else 0
    ap.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
