"""Process bookkeeping for bin/run (contract §6.6 — V1.2.1): background process groups and the
20-call no-progress counter. Both are reset by bin/turn begin."""
import hashlib, os, signal, subprocess, time
from .atomic import write_json, read_json
from .paths import state_dir

OWNED = {
    "core-builder": ["stage-*"],
    "gate-verifier": ["verification", "review/VERDICT.md"],
    "lead-architect": ["plan"],
    "craft-reviewer": ["review/stage-*"],
}


def _f(seat, name):
    return os.path.join(state_dir(), "turn", f"{seat}-{name}.json")


def record_group(seat, pgid):
    d = read_json(_f(seat, "pgids"), {"pgids": []})
    if pgid not in d["pgids"]:
        d["pgids"].append(pgid)
    write_json(_f(seat, "pgids"), d)


def _members(pgid):
    """Live (non-zombie) processes of a process group, read from /proc. Zombies do not count:
    a killed child whose parent already exited may linger as a zombie when PID 1 does not reap."""
    alive = []
    for d in os.listdir("/proc"):
        if not d.isdigit():
            continue
        try:
            stat = open(f"/proc/{d}/stat").read()
        except OSError:
            continue
        fields = stat[stat.rfind(")") + 2:].split()
        if fields[0] != "Z" and int(fields[2]) == pgid:
            alive.append(int(d))
    return alive


def group_alive(pgid):
    if not pgid:
        return False
    if os.path.isdir("/proc/self"):
        return bool(_members(pgid))
    try:
        os.killpg(pgid, 0)
        return True
    except (ProcessLookupError, PermissionError):
        return False


def pid_alive(pid):
    try:
        stat = open(f"/proc/{pid}/stat").read()
        return stat[stat.rfind(")") + 2] != "Z"
    except OSError:
        return False


def _kill_pgids(pgids, grace_s=1.5):
    uniq = [int(g) for g in dict.fromkeys(pgids) if g]
    if not uniq:
        return
    for g in uniq:
        try:
            os.killpg(g, signal.SIGTERM)
        except ProcessLookupError:
            pass
    deadline = time.time() + max(0.0, grace_s)
    while time.time() < deadline and any(group_alive(g) for g in uniq):
        time.sleep(0.05)
    for g in uniq:
        if group_alive(g):
            try:
                os.killpg(g, signal.SIGKILL)
            except ProcessLookupError:
                pass
    kill_end = time.time() + 0.5
    while time.time() < kill_end and any(group_alive(g) for g in uniq):
        time.sleep(0.05)


def kill_seat_job(seat, grace_s=1.5):
    """V1.3.7 P4 (K-P4-8): terminate any live attachable job of `seat` and mark meta done/lost."""
    st = state_dir()
    cur_p = os.path.join(st, "jobs", f"current-{seat}.json")
    cur = read_json(cur_p)
    if isinstance(cur, dict) and cur.get("jid"):
        jd = os.path.join(st, "jobs", str(cur["jid"]))
        meta_p = os.path.join(jd, "meta.json")
        meta = read_json(meta_p)
        if isinstance(meta, dict) and not meta.get("done"):
            child = (read_json(os.path.join(jd, "child.json"), {}) or {}).get("pgid")
            meta.update(done=True, lost=True, rc=137)
            write_json(meta_p, meta)
            _kill_pgids([child, meta.get("pgid")], grace_s=grace_s)
    try:
        os.unlink(os.path.join(st, "defer", f"{seat}.json"))
    except FileNotFoundError:
        pass


def reap(seat):
    d = read_json(_f(seat, "pgids"), {"pgids": []})
    for g in d["pgids"]:
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(g, sig)
            except ProcessLookupError:
                break
    write_json(_f(seat, "pgids"), {"pgids": []})


def fingerprint(seat, repo, exclude=()):
    """Hash of the seat's changed working files. `exclude` lists path fragments a running job
    writes itself (vendor-fetch -> '/vendor/', gate -> 'review/'), so a job never changes its own
    identity and kills itself on re-attach (V1.2.2, re-audit M3)."""
    pats = OWNED.get(seat, [])
    p = subprocess.run(["git", "-C", repo, "status", "--porcelain", "-uall", "--", *pats], capture_output=True, text=True)
    lines = [l for l in p.stdout.splitlines() if not any(x in "/" + l[3:] for x in exclude)]
    h = hashlib.sha256("\n".join(lines).encode())
    for line in lines:
        f = os.path.join(repo, line[3:].strip().strip('"'))
        if os.path.isfile(f):
            st = os.stat(f)
            h.update(f"{f}:{st.st_mtime_ns}:{st.st_size}".encode())
    return h.hexdigest()


def count_call(seat, repo, limit=20):
    """Returns the banner text when `limit` consecutive calls saw no owned-file change, else ''."""
    fp = fingerprint(seat, repo)
    d = read_json(_f(seat, "calls"), {"fp": None, "n": 0})
    d = {"fp": fp, "n": d["n"] + 1 if d["fp"] == fp else 0}
    write_json(_f(seat, "calls"), d)
    if d["n"] >= limit:
        return f"NO-PROGRESS: {d['n']} calls without a file change — commit BLOCKED/ESCALATE (NO_PROGRESS) now.\n"
    return ""


def reset(seat):
    for name in ("calls",):
        try:
            os.unlink(_f(seat, name))
        except FileNotFoundError:
            pass
    reap(seat)
