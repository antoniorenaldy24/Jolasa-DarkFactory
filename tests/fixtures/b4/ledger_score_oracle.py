#!/usr/bin/env python3
"""Doc 27 K18a.5 oracle: the optional ledger headers SCORE_OBJECTIVE and BASELINE_ENV.

parse(lines) -> (ok, {"score_objective": str|None, "baseline_env": [[NAME, VALUE], ...]} | n_errors)

* `SCORE_OBJECTIVE: <text>` at most once; text stripped, 1..200 chars, no control character.
* `BASELINE_ENV: NAME=VALUE[ NAME=VALUE]...` at most once; 1..4 pairs separated by spaces;
  NAME matches ^[A-Z][A-Z0-9_]{0,63}$, is not credential-named (SECRET_ENV_NAME below, copied
  verbatim from bin/lib/dfturn/secretscan.py), is not in RESERVED_NAMES and does not start with
  a RESERVED_PREFIXES entry; VALUE matches ^[A-Za-z0-9._:/-]{1,64}$; names are unique.
* Lines with other prefixes are ignored here (the rest of parse_ledger handles them).

The repo's `plan.parse_ledger(text)` must accept a ledger iff the rest of the ledger is valid
and parse() is ok, and must then return the two keys with exactly these values (baseline_env
as a list of [name, value] lists in header order; [] when absent).

usage: python3 -B -I ledger_score_oracle.py --selftest
"""
from __future__ import annotations

import re
import sys

SECRET_ENV_NAME = re.compile(
    r"(?i)(^|_)(API_?KEY|KEYS?|TOKENS?|SECRETS?|PASSWORD|PASSWD|PASS|CREDENTIALS?|COOKIE|AUTH)(_|$)")
NAME_RX = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
VALUE_RX = re.compile(r"^[A-Za-z0-9._:/-]{1,64}$")
RESERVED_NAMES = {"PORT", "PATH", "HOME", "HOSTNAME", "PWD", "USER", "LANG", "TZ", "SHELL", "TERM"}
RESERVED_PREFIXES = ("DF_", "PYTHON", "LD_", "DOCKER", "OPENCODE", "BAND", "OPENROUTER")
CTRL_RX = re.compile(r"[\x00-\x1f\x7f]")


def _name_ok(n):
    return (bool(NAME_RX.match(n)) and not SECRET_ENV_NAME.search(n)
            and n not in RESERVED_NAMES and not n.startswith(RESERVED_PREFIXES))


def parse(lines):
    errs = 0
    obj = None
    env = []
    seen_obj = seen_env = False
    for raw in lines:
        line = raw.strip()
        if line.startswith("SCORE_OBJECTIVE:"):
            val = line.split(":", 1)[1].strip()
            if seen_obj or not (1 <= len(val) <= 200) or CTRL_RX.search(val):
                errs += 1
            else:
                obj = val
            seen_obj = True
        elif line.startswith("BASELINE_ENV:"):
            val = line.split(":", 1)[1].strip()
            pairs = val.split()
            names = set()
            ok = not seen_env and 1 <= len(pairs) <= 4
            parsed = []
            for p in pairs if ok else []:
                if p.count("=") < 1:
                    ok = False
                    break
                n, v = p.split("=", 1)
                if not _name_ok(n) or not VALUE_RX.match(v) or n in names:
                    ok = False
                    break
                names.add(n)
                parsed.append([n, v])
            if ok:
                env = parsed
            else:
                errs += 1
            seen_env = True
    if errs:
        return False, errs
    return True, {"score_objective": obj, "baseline_env": env}


def _env(name, value):
    return "BASELINE_ENV: " + name + "=" + value


VECTORS = [
    # (id, header lines, expected ok, expected value or None)
    ("O01", [], True, {"score_objective": None, "baseline_env": []}),
    ("O02", ["SCORE_OBJECTIVE: maximise the mean relative score over varied workloads"], True,
     {"score_objective": "maximise the mean relative score over varied workloads", "baseline_env": []}),
    ("O03", ["SCORE_OBJECTIVE: x", "BASELINE_ENV: POLICY=start"], True,
     {"score_objective": "x", "baseline_env": [["POLICY", "start"]]}),
    ("O04", ["BASELINE_ENV: POLICY=start MODE=simple LEVEL=0 PLAN_V=1.2"], True,
     {"score_objective": None, "baseline_env": [["POLICY", "start"], ["MODE", "simple"], ["LEVEL", "0"], ["PLAN_V", "1.2"]]}),
    ("O05", ["SCORE_OBJECTIVE:"], False, None),
    ("O06", ["SCORE_OBJECTIVE: " + "a" * 201], False, None),
    ("O07", ["SCORE_OBJECTIVE: a", "SCORE_OBJECTIVE: b"], False, None),
    ("O08", [_env("API_KEY", "x")], False, None),
    ("O09", [_env("SERVICE_TOKEN", "x")], False, None),
    ("O10", [_env("DB_PASSWORD", "x")], False, None),
    ("O11", [_env("MY_SECRET", "x")], False, None),
    ("O12", ["BASELINE_ENV: AUTH_MODE=off"], False, None),
    ("O13", ["BASELINE_ENV: PORT=9090"], False, None),
    ("O14", ["BASELINE_ENV: DF_SEAT=x"], False, None),
    ("O15", ["BASELINE_ENV: PYTHONPATH=/x"], False, None),
    ("O16", ["BASELINE_ENV: LD_PRELOAD=/x.so"], False, None),
    ("O17", ["BASELINE_ENV: policy=start"], False, None),
    ("O18", ["BASELINE_ENV: POLICY=a b"], False, None),
    ("O19", ["BASELINE_ENV: POLICY=$(id)"], False, None),
    ("O20", ["BASELINE_ENV: POLICY=" + "v" * 65], False, None),
    ("O21", ["BASELINE_ENV: A=1 B=2 C=3 D=4 E=5"], False, None),
    ("O22", ["BASELINE_ENV: POLICY=a POLICY=b"], False, None),
    ("O23", ["BASELINE_ENV: POLICY"], False, None),
    ("O24", ["BASELINE_ENV: POLICY=a", "BASELINE_ENV: MODE=b"], False, None),
    ("O25", ["BASELINE_ENV: POLICY=a=b"], False, None),
    ("O26", ["BASELINE_ENV:"], False, None),
    ("O27", ["BASELINE_ENV: KEYSPACE=wide"], True, {"score_objective": None, "baseline_env": [["KEYSPACE", "wide"]]}),
    ("O28", ["BASELINE_ENV: STRATEGY=v2:fast/x"], True, {"score_objective": None, "baseline_env": [["STRATEGY", "v2:fast/x"]]}),
    ("O29", ["BASELINE_ENV: BANDWIDTH=1"], False, None),
    ("O30", ["SCORE_OBJECTIVE: tab\there"], False, None),
]


def _selftest():
    bad = []
    for vid, lines, ok, val in VECTORS:
        got_ok, got = parse(lines)
        if got_ok is not ok or (ok and got != val):
            bad.append(vid)
    print(f"ledger_score_oracle: {len(VECTORS)} vectors, {len(bad)} mismatches {bad}")
    return 1 if bad else 0


if __name__ == "__main__":
    if sys.argv[1:] == ["--selftest"]:
        sys.exit(_selftest())
    print(__doc__)
    sys.exit(2)
