"""V1.3.4 T8: `SPEC_FILE: <path>` dispatches.

The BAND web UI accepts at most 5,000 characters of pasted text and the room export drops
attachments, while real stage-1 specs run from 12,848 B (TLV dispatch) to 32,734 B (SF dossier).
So the human dispatches a path. bin/turn (never a seat: seats cannot read outside the repo)
reads the file from one of the configured kickoff roots and materializes it byte for byte as
plan/stage-N/dispatch.md. stage-N/ is the builder's graded folder, so the spec never goes there.
"""
import hashlib
import os
import re

MENTION_RX = re.compile(r"@\[\[[^\]\s]*\]\]")        # BAND mention markup: @[[<participant id>]]
LEADING_HANDLES_RX = re.compile(r"^(?:@\S+(?:\s+|$))+")
SPEC_FILE_PREFIX = "SPEC_FILE:"
MAX_SPEC_BYTES = 1024 * 1024


class SpecFileError(Exception):
    """The dispatch names a SPEC_FILE that bin/turn will not read; str() says why."""


def requested_path(body):
    """None for an ordinary dispatch; the path for `SPEC_FILE: <path>` (mentions around it are
    ignored). A SPEC_FILE dispatch holds nothing else: other text would be steering that the
    file does not carry, so it is refused rather than dropped."""
    text = MENTION_RX.sub(" ", body or "").replace("\r\n", "\n")
    lines = [LEADING_HANDLES_RX.sub("", l.strip()) for l in text.split("\n")]
    lines = [l for l in lines if l]
    hits = [l for l in lines if l.startswith(SPEC_FILE_PREFIX)]
    if not hits:
        return None
    if len(lines) != 1:
        raise SpecFileError("a SPEC_FILE dispatch is the single line `SPEC_FILE: <absolute path>`; "
                            "put everything else in the file")
    path = hits[0][len(SPEC_FILE_PREFIX):].strip()
    if not path:
        raise SpecFileError("SPEC_FILE names no path")
    return path


def _inside(real, root):
    root = os.path.realpath(root)
    return real == root or real.startswith(root.rstrip("/") + "/")


def load(path, roots, max_bytes=MAX_SPEC_BYTES):
    """(text, info) for a spec file inside one of `roots`; SpecFileError otherwise.
    info = {path, bytes, sha256} of the file as read; the text is the exact UTF-8 content."""
    if not os.path.isabs(path):
        raise SpecFileError(f"SPEC_FILE path must be absolute: {path}")
    roots = [r for r in (roots or []) if r and os.path.isabs(r)]
    if not roots:
        raise SpecFileError("no kickoff_roots are configured (config.json kickoff_roots or DF_KICKOFF_ROOTS)")
    real = os.path.realpath(path)
    if not any(_inside(real, r) for r in roots):
        raise SpecFileError(f"{path} is outside the kickoff roots ({', '.join(roots)})")
    if not os.path.isfile(real):
        raise SpecFileError(f"{path} is not a readable file")
    with open(real, "rb") as f:
        data = f.read(max_bytes + 1)
    if not data:
        raise SpecFileError(f"{path} is empty")
    if len(data) > max_bytes:
        raise SpecFileError(f"{path} is larger than {max_bytes} bytes")
    if b"\x00" in data:
        raise SpecFileError(f"{path} is not a text file")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SpecFileError(f"{path} is not UTF-8 ({exc.reason} at byte {exc.start})") from None
    return text, {"path": path, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
