"""Git mechanics of bin/turn (contract §5.1, §7.1, §4.7): flock + private index, empty commits,
stage-init copy, rollback of stage-<n>/ and debris cleanup. No model ever runs these commands."""
import contextlib, os, shutil, subprocess, tempfile, threading, time
if os.name != "posix":
    raise ImportError("dfref.gitops needs Linux/WSL2 (fcntl, setsid); run the conformance kit inside WSL2")
import fcntl
from .paths import state_dir


def git(repo, *args, env=None, check=True, input=None):
    e = dict(os.environ)
    if env:
        e.update(env)
    p = subprocess.run(["git", "-C", repo, *args], env=e, capture_output=True, text=True, input=input)
    if check and p.returncode != 0:
        raise GitError(p.returncode, " ".join(args), p.stdout + p.stderr)
    return p


class GitError(Exception):
    def __init__(self, rc, cmd, out):
        super().__init__(f"git {cmd} -> rc={rc}\n{out}")
        self.rc, self.out = rc, out


_DEPTH = threading.local()


@contextlib.contextmanager
def repo_lock(timeout=30):
    """flock on $DF_STATE/git.lock; re-entrant within one thread (stage_init -> restore_dir)."""
    if getattr(_DEPTH, "n", 0):
        _DEPTH.n += 1
        try:
            yield
        finally:
            _DEPTH.n -= 1
        return
    os.makedirs(state_dir(), exist_ok=True)
    fd = os.open(os.path.join(state_dir(), "git.lock"), os.O_CREAT | os.O_RDWR, 0o600)
    deadline = time.time() + timeout
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except BlockingIOError:
            if time.time() > deadline:
                raise TimeoutError("repo lock")
            time.sleep(0.1)
    _DEPTH.n = 1
    try:
        yield
    finally:
        _DEPTH.n = 0
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def has_head(repo):
    return git(repo, "rev-parse", "--verify", "-q", "HEAD", check=False).returncode == 0


def ident_env(author):
    mail = f"{author}@factory.local"
    return {"GIT_AUTHOR_NAME": author, "GIT_AUTHOR_EMAIL": mail,
            "GIT_COMMITTER_NAME": author, "GIT_COMMITTER_EMAIL": mail}


def commit(repo, author, subject, paths=(), body="", empty=False, turn=True, extra_env=None):
    """Commit `paths` (pathspecs of the seat's owned files + bin/turn-owned files) with a private
    index. `empty=True` commits nothing but the event (builder BLOCKED, verifier NO_PROGRESS)."""
    with repo_lock():
        fd, idx = tempfile.mkstemp(prefix="df-idx-", dir=state_dir())
        os.close(fd)
        os.unlink(idx)
        env = {"GIT_INDEX_FILE": idx, **ident_env(author)}
        if turn:
            env["DF_TURN"] = "1"
        if extra_env:
            env.update(extra_env)
        try:
            if has_head(repo):
                git(repo, "read-tree", "HEAD", env=env)
            if not empty and paths:
                git(repo, "add", "-A", "--", *paths, env=env)
            msg = subject + ("\n\n" + body if body else "")
            git(repo, "commit", "-q", "--allow-empty", "-F", "-", env=env, input=msg)
        finally:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(idx)
        git(repo, "read-tree", "HEAD")            # main index mirrors HEAD; seats never stage
        return git(repo, "rev-parse", "HEAD").stdout.strip()


def stage_init(repo, n):
    """Stage n>1: commit an exact copy of HEAD:stage-<n-1>/ as stage-<n>/ (factory-bot) and
    materialise it. Idempotent (V1.2.1): a second call — redelivery, re-inject, crash recovery —
    only re-materialises. If stage-<n-1>/ was never committed (previous stage BLOCKED early) the
    new stage starts empty. Returns the commit to use as `stage_init_sha` (None = empty start)."""
    os.makedirs(os.path.join(repo, f"stage-{n}"), exist_ok=True)
    if n < 2:
        return None
    with repo_lock():
        if git(repo, "rev-parse", "--verify", "-q", f"HEAD:stage-{n}", check=False).returncode == 0:
            init = git(repo, "log", "-1", "--format=%H", "--grep", f"^S{n}/PLAN/A1/INIT -> INIT", check=False).stdout.strip()
            wt = os.path.join(repo, f"stage-{n}")
            if not any(os.scandir(wt)):          # re-materialise only a missing/empty copy; never
                restore_dir(repo, f"stage-{n}", init or "HEAD")   # overwrite work already on disk
            return init or git(repo, "rev-parse", "HEAD").stdout.strip()
        r = git(repo, "rev-parse", "--verify", "-q", f"HEAD:stage-{n-1}", check=False)
        if r.returncode != 0:
            return None
        prev = r.stdout.strip()
        fd, idx = tempfile.mkstemp(prefix="df-idx-", dir=state_dir())
        os.close(fd)
        os.unlink(idx)
        env = {"GIT_INDEX_FILE": idx, "DF_TURN": "1", **ident_env("factory-bot")}
        try:
            git(repo, "read-tree", "HEAD", env=env)
            git(repo, "read-tree", f"--prefix=stage-{n}/", prev, env=env)
            git(repo, "commit", "-q", "-m", f"S{n}/PLAN/A1/INIT -> INIT in:B", env=env)
        finally:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(idx)
        git(repo, "read-tree", "HEAD")
        sha = git(repo, "rev-parse", "HEAD").stdout.strip()
        restore_dir(repo, f"stage-{n}", sha)
        return sha


def stash_dir(repo, rel):
    src = os.path.join(repo, rel)
    if os.path.isdir(src) and os.listdir(src):
        dst = os.path.join(state_dir(), "stash", f"{int(time.time()*1000)}-{os.getpid()}-{rel.replace('/', '_')}")
        shutil.copytree(src, dst)
        return dst
    return None


def restore_dir(repo, rel, commit):
    """Make working-tree `rel` identical to `<commit>:rel`. `commit` MUST be a commit (sha or ref)
    or None (= empty directory). Anything else raises BEFORE touching the directory (V1.2.1:
    a subtree sha used to wipe the directory silently). Old content is copied to $DF_STATE/stash/."""
    src_tree = None
    if commit is not None:
        t = git(repo, "cat-file", "-t", commit, check=False).stdout.strip()
        if t != "commit":
            raise ValueError(f"restore_dir: {commit!r} is a {t or 'missing object'}, not a commit")
        r = git(repo, "rev-parse", "--verify", "-q", f"{commit}:{rel}", check=False)
        src_tree = r.stdout.strip() if r.returncode == 0 else None
    tar = None
    if src_tree:
        tar = subprocess.run(["git", "-C", repo, "archive", "--format=tar", src_tree], capture_output=True, check=True).stdout
    stash_dir(repo, rel)
    dst = os.path.join(repo, rel)
    shutil.rmtree(dst, ignore_errors=True)
    os.makedirs(dst, exist_ok=True)
    if tar:
        subprocess.run(["tar", "-x", "-C", dst], input=tar, check=True)


def tree_of_worktree(repo, rel):
    """Tree sha of working-tree `rel` honouring .gitignore, computed with a private index under the
    repo lock (bin/preflight and bin/turn commit use the same function)."""
    with repo_lock():
        fd, idx = tempfile.mkstemp(prefix="df-idx-", dir=state_dir())
        os.close(fd)
        os.unlink(idx)
        env = {"GIT_INDEX_FILE": idx}
        try:
            if has_head(repo):
                git(repo, "read-tree", "HEAD", env=env)
            git(repo, "add", "-A", "--", rel, env=env)
            full = git(repo, "write-tree", env=env).stdout.strip()
            r = git(repo, "rev-parse", "--verify", "-q", f"{full}:{rel}", env=env, check=False)
            return r.stdout.strip() if r.returncode == 0 else None
        finally:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(idx)
