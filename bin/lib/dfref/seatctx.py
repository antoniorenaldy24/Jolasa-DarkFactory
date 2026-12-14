"""Process-tree seat identity & trusted DF_* resolution (V1.3.6 B2 T8 / A2-8.2).

Determines whether the current process is executing inside a seat process tree
spawned under `seat-launch --seat <name> -- <cmd...>`. When inside a seat
process tree, all TRUSTED `DF_*` variables are read exclusively from the
authoritative `/proc/<launcher_pid>/environ` (ignoring any `os.environ`
mutations made by seat code). Outside a seat tree (adapter, operator, tests),
`seat_context()` returns None and `trusted_env()` falls back to `os.environ`.

Python 3.10.12 compatible, stdlib only.
"""
from dataclasses import dataclass
import os
import re
from typing import Dict, Iterable, List, Optional, Tuple

SEATS = ("lead-architect", "core-builder", "gate-verifier", "craft-reviewer")


class SeatCtxTamper(RuntimeError):
    """Raised when seat-launch ancestor metadata is inconsistent or unreadable."""


class SeatIdentityMismatch(RuntimeError):
    """Raised when process DF_SEAT env contradicts the authoritative launcher seat."""


@dataclass(frozen=True)
class SeatCtx:
    seat: str
    launcher_pid: int
    trusted: Dict[str, str]


_CACHE_PID: Optional[int] = None
_CACHE_SET: bool = False
_CACHE_VAL: Optional[SeatCtx] = None


def clear_cache() -> None:
    global _CACHE_PID, _CACHE_SET, _CACHE_VAL
    _CACHE_PID = None
    _CACHE_SET = False
    _CACHE_VAL = None


def _parse_stat_ppid(pid: int) -> Optional[int]:
    try:
        with open(f"/proc/{pid}/stat", "r", encoding="utf-8", errors="replace") as f:
            data = f.read()
    except OSError:
        return None
    rp = data.rfind(")")
    if rp == -1:
        return None
    fields = data[rp + 2:].split()
    if len(fields) < 2:
        return None
    try:
        return int(fields[1])
    except ValueError:
        return None


def _read_cmdline(pid: int) -> List[str]:
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            raw = f.read()
    except OSError:
        return []
    if not raw:
        return []
    parts = raw.split(b"\x00")
    if parts and parts[-1] == b"":
        parts = parts[:-1]
    return [p.decode("utf-8", "surrogateescape") for p in parts]


def _match_seat_launch_argv(argv: List[str]) -> Optional[str]:
    if not argv:
        return None
    idx = None
    b0 = os.path.basename(argv[0])
    if b0 == "seat-launch":
        idx = 0
    elif b0.startswith("python"):
        j = 1
        while j < len(argv):
            tok = argv[j]
            if tok in ("-c", "-m", "--"):
                break
            if tok.startswith("-"):
                if tok in ("-W", "-X", "-Q") and j + 1 < len(argv):
                    j += 2
                else:
                    j += 1
                continue
            if os.path.basename(tok) == "seat-launch":
                idx = j
            break
    if idx is None:
        return None
    if idx + 3 < len(argv) and argv[idx + 1] == "--seat" and argv[idx + 2] in SEATS and argv[idx + 3] == "--":
        return argv[idx + 2]
    return None


def _read_df_environ(pid: int) -> Dict[str, str]:
    try:
        with open(f"/proc/{pid}/environ", "rb") as f:
            raw = f.read()
    except OSError as exc:
        raise SeatCtxTamper(f"cannot read launcher {pid} environ: {exc}") from exc
    out: Dict[str, str] = {}
    for entry in raw.split(b"\x00"):
        if not entry or b"=" not in entry:
            continue
        k_b, v_b = entry.split(b"=", 1)
        k = k_b.decode("utf-8", "surrogateescape")
        if k.startswith("DF_"):
            out[k] = v_b.decode("utf-8", "surrogateescape")
    return out


def _ancestors_from(start_pid: int) -> List[int]:
    chain: List[int] = []
    seen = {start_pid}
    pid = _parse_stat_ppid(start_pid)
    while pid is not None and pid > 1 and pid not in seen:
        seen.add(pid)
        chain.append(pid)
        pid = _parse_stat_ppid(pid)
    return chain


def seat_context(*, refresh: bool = False) -> Optional[SeatCtx]:
    """Return authoritative SeatCtx if running inside a seat-launch tree, else None."""
    global _CACHE_PID, _CACHE_SET, _CACHE_VAL
    cur_pid = os.getpid()
    if not refresh and _CACHE_SET and _CACHE_PID == cur_pid:
        return _CACHE_VAL

    launchers: List[Tuple[int, str]] = []
    for anc in _ancestors_from(cur_pid):
        seat = _match_seat_launch_argv(_read_cmdline(anc))
        if seat is not None:
            launchers.append((anc, seat))

    if not launchers:
        _CACHE_PID, _CACHE_SET, _CACHE_VAL = cur_pid, True, None
        return None

    seats = {s for _, s in launchers}
    if len(seats) > 1:
        raise SeatCtxTamper(f"conflicting seat-launch ancestors: {sorted(seats)}")

    # Outermost launcher is closest to factory-ctl (last in parent-walk order).
    outer_pid, outer_seat = launchers[-1]
    outer_env = _read_df_environ(outer_pid)
    outer_env["DF_SEAT"] = outer_seat

    for inner_pid, _ in launchers[:-1]:
        inner_env = _read_df_environ(inner_pid)
        inner_env["DF_SEAT"] = outer_seat
        if inner_env != outer_env:
            raise SeatCtxTamper("nested seat-launch ancestors disagree on trusted DF_* env")

    ctx = SeatCtx(seat=outer_seat, launcher_pid=outer_pid, trusted=outer_env)
    _CACHE_PID, _CACHE_SET, _CACHE_VAL = cur_pid, True, ctx
    return ctx


def trusted_env(name: str, default: Optional[str] = None) -> Optional[str]:
    """Read a TRUSTED DF_* variable: launcher environ in seat context, os.environ otherwise."""
    ctx = seat_context()
    if ctx is not None:
        return ctx.trusted.get(name, default)
    return os.environ.get(name, default)


def check_seat_identity() -> Optional[str]:
    """Verify DF_SEAT env does not contradict the authoritative launcher seat.
    Returns launcher seat in seat context, else None."""
    ctx = seat_context()
    if ctx is None:
        return None
    if "DF_SEAT" in os.environ:
        env_seat = os.environ.get("DF_SEAT", "").strip()
        if env_seat != ctx.seat:
            raise SeatIdentityMismatch(
                f"seat identity mismatch: DF_SEAT={env_seat!r} != launcher seat {ctx.seat!r}"
            )
    return ctx.seat


def has_trusted_tool_ancestor(rel_tools: Iterable[str]) -> bool:
    """True when an ancestor between this process and launcher_pid executed one of
    `<trusted_repo>/<rel_tool>` (used by hookcheck to verify DF_TURN came from bin/turn)."""
    ctx = seat_context()
    if ctx is None:
        return False
    repo = ctx.trusted.get("DF_REPO") or ""
    if not repo:
        return False
    repo_real = os.path.realpath(repo)
    targets = {os.path.realpath(os.path.join(repo_real, rel)) for rel in rel_tools}
    for anc in _ancestors_from(os.getpid()):
        if anc == ctx.launcher_pid:
            break
        try:
            exe_path = os.readlink(f"/proc/{anc}/exe")
        except OSError:
            continue
        exe_base = os.path.basename(exe_path)
        if not re.match(r"^python(?:\d+(?:\.\d+)*)?$", exe_base):
            continue
        argv = _read_cmdline(anc)
        if len(argv) < 2:
            continue
        script_tok = None
        j = 1
        while j < len(argv):
            tok = argv[j]
            if tok in ("-c", "-m", "--"):
                break
            if tok.startswith("-"):
                if tok in ("-W", "-X", "-Q") and j + 1 < len(argv):
                    j += 2
                else:
                    j += 1
                continue
            script_tok = tok
            break
        if not script_tok:
            continue
        cand = script_tok if os.path.isabs(script_tok) else os.path.join(repo_real, script_tok)
        if os.path.realpath(cand) in targets:
            return True
    return False
