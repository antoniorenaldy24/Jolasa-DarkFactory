"""V1.3.4 T3: the organizers' credential scan, shared by the pre-commit hook, bin/preflight,
bin/run, bin/turn's repo writer and the gate's JSON writer.

SECRETS, the file selection (TEXT_SUFFIXES, TEXT_NAMES, SKIP_DIRS) and the room exemption are
copied verbatim from harness/check.py of the sf-buildathon-2026 kickoff package (sha256
711825bb32e16bd2ace5ca25f14556387d6bd54042db9fec0d8ae59344ed0759 over the LF-normalised file, as
listed in its kickoff-manifest.json). Where the three known packages differ, the strictest
variant wins, so anything one of them would flag is flagged here:
  * `.json` counts as config (SF and WD; tlv-buildathon-2026 drops it);
  * url-credentials is also matched without the `[redacted]` exemption, and the per-stage
    `room-<n>.json` downloads count as config, both as in dark-factory-wearedevs
    harness/check.py (sha256 42a269afdb2d181b70ff0f140a17f7c93a16ca05ce881b91c78806182881b6a1).
Reports name the file and the pattern, never the matched text.
"""
import json
import os
import re

# ---- verbatim from sf-buildathon-2026 harness/check.py ----
SECRETS = (
    # A token, not the word after "bearer": 20+ characters with a digit in them.
    # `bearer authentication` in a comment is prose, and `check` fails a submission.
    ("bearer-token", r"(?i)\bbearer\s+(?=[A-Za-z0-9._\-]*\d)[A-Za-z0-9._\-]{20,}"),
    ("api-key", r"\bsk-[A-Za-z0-9._\-]{16,}"),
    ("aws-access-key", r"\bAKIA[0-9A-Z]{16}\b"),
    ("github-token", r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
    ("env-assignment", r"(?i)\b[A-Z0-9_]*(?:KEY|TOKEN|SECRET|PASSWORD)\s*=\s*\S+"),
    # No quote or backslash in the user or password: in code, they end the URL.
    # `[redacted]` as the whole password is Band's download redacting one.
    ("url-credentials", r"""(?<=://)[^/\s:@"'\\]+:(?!\[redacted\]@)[^/\s@"'\\]+(?=@)"""),
)
ROOM = "room.json"
STAGE_ROOM = re.compile(r"^room-([1-4])\.json$")
TEXT_SUFFIXES = {".md", ".py", ".txt", ".json", ".jsonl", ".yml", ".yaml", ".toml",
                 ".env", ".cfg", ".ini", ".js", ".ts", ".sh", ".go", ".rb", ".rs", ".java"}
TEXT_NAMES = {"Dockerfile", ".env", ".envrc", "Makefile"}
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "target", "dist"}
CONFIG_ONLY = {"env-assignment"}
CONFIG_SUFFIXES = {".env", ".yml", ".yaml", ".toml", ".cfg", ".ini", ".json"}
# ---- end of the verbatim copy ----

# dark-factory-wearedevs harness/check.py: the same url-credentials shape without the exemption.
STRICT_EXTRA = (
    ("url-credentials", r"""(?<=://)[^/\s:@"'\\]+:[^/\s@"'\\]+(?=@)"""),
)
_PATTERNS = tuple((name, re.compile(rx)) for name, rx in SECRETS + STRICT_EXTRA)
NAMES = tuple(dict.fromkeys(name for name, _ in _PATTERNS))

HINTS = {
    "bearer-token": "Build test credentials at run time (for example 'tok' + '7' * 24) instead of writing one as a literal.",
    "api-key": "Read keys from the environment at run time; never write an sk- literal, not even in tests or docs.",
    "aws-access-key": "Never commit cloud keys; read them from the environment at run time.",
    "github-token": "Never commit tokens; read them from the environment at run time.",
    "env-assignment": ("Config files (.env, .json, .yml, .yaml, .toml, .cfg, .ini, Dockerfile, Makefile) must not assign "
                       "a value to a name ending in KEY, TOKEN, SECRET or PASSWORD; pass it at run time or rename the setting."),
    "url-credentials": "Never put user:password@ in a URL; pass the credentials separately at run time.",
}


def _parts(rel):
    return rel.replace("\\", "/").strip("/").split("/")


def scannable(rel):
    """True when the organizers' scan reads this repository-relative path."""
    parts = _parts(rel)
    if SKIP_DIRS & set(parts):
        return False
    name = parts[-1]
    return os.path.splitext(name)[1].lower() in TEXT_SUFFIXES or name in TEXT_NAMES


def is_config(rel):
    """True when `NAME=value` counts (config files). Only the root `room.json` is exempt: SF and
    TLV also exempt the per-stage `room-<n>.json` (STAGE_ROOM), but WD does not know them and
    reads them as config, so the strict scan does too."""
    rel = "/".join(_parts(rel))
    name = rel.rsplit("/", 1)[-1]
    config = os.path.splitext(name)[1].lower() in CONFIG_SUFFIXES or name in TEXT_NAMES
    return config and rel != ROOM


def _text(data):
    text = data.decode("utf-8", errors="replace") if isinstance(data, bytes) else str(data)
    return text.replace("\r\n", "\n").replace("\r", "\n")      # read_text() newline handling


def scan(text, config):
    """Pattern names that match `text`, in the official order, without duplicates."""
    text = _text(text)
    found = []
    for name, rx in _PATTERNS:
        if name in CONFIG_ONLY and not config:
            continue
        if name not in found and rx.search(text):
            found.append(name)
    return found


def scan_path(rel, data):
    """Pattern names for the file `rel` holding `data` (bytes or str); [] when not scanned."""
    return scan(data, is_config(rel)) if scannable(rel) else []


def scan_tree(root, prefix=""):
    """[(relative path, pattern name)] for every scanned regular file under `root` (no symlinks)."""
    hits = []
    for cur, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        for fn in sorted(files):
            full = os.path.join(cur, fn)
            rel = prefix + os.path.relpath(full, root).replace(os.sep, "/")
            if os.path.islink(full) or not os.path.isfile(full) or not scannable(rel):
                continue
            try:
                with open(full, "rb") as f:
                    data = f.read()
            except OSError:
                continue
            hits += [(rel, name) for name in scan_path(rel, data)]
    return hits


def placeholder(name):
    # No colon inside: a colon placeholder between a scheme separator and an at-sign would
    # itself match url-credentials.
    return f"[REDACTED-{name}]"


def redact(text, config):
    """`text` with every match replaced by [REDACTED-<name>]; env-assignment only when `config`."""
    for _ in range(3):
        for name, rx in _PATTERNS:
            if name in CONFIG_ONLY and not config:
                continue
            text = rx.sub(placeholder(name), text)
        if not scan(text, config):
            break
    return text


def safe_json_text(text):
    """The same JSON value as text the scan cannot flag: every `=` becomes \\u003d (JSON has `=`
    only inside strings), then credential-shaped literals are redacted. ValueError if not JSON."""
    json.loads(text)
    out = redact(text.replace("=", "\\u003d"), config=True)
    json.loads(out)
    return out


def safe_repo_text(rel, text):
    """What bin/turn and the gate may write to `rel`: JSON stays JSON, other scanned text is redacted."""
    if not scannable(rel):
        return text
    if rel.endswith(".json"):
        try:
            return safe_json_text(text)
        except ValueError:
            pass
    return redact(text, is_config(rel))


# V1.3.4 T5: environment variables named like a credential are never handed to a child process
# (bin/run commands, the adapter's hooks). Parts are split on `_`, so GIT_AUTHOR_NAME stays.
SECRET_ENV_NAME = re.compile(
    r"(?i)(^|_)(API_?KEY|KEYS?|TOKENS?|SECRETS?|PASSWORD|PASSWD|PASS|CREDENTIALS?|COOKIE|AUTH)(_|$)")


def without_secret_names(env):
    """A copy of `env` without the BAND_API_KEY* family and any other credential-named variable."""
    return {k: v for k, v in env.items() if not SECRET_ENV_NAME.search(k)}


def refusal(rel, name):
    """One-line refusal for a seat: the file, the pattern and what to do, never the value."""
    article = "an" if name[0] in "aeiou" else "a"
    extra = " Under vendor/, delete that file if the service does not need it (docs, tests, examples)." \
        if "/vendor/" in "/" + rel else ""
    return (f"{rel}: looks like it holds {article} {name}; the organizers' credential scan would keep the entry "
            f"out of the ranking. {HINTS[name]}{extra}")
