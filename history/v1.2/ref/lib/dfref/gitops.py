"""Git mechanics of bin/turn (contract §5.1, §7.1, §4.7): flock + private index, empty commits,
stage-init copy, rollback of stage-<n>/ and debris cleanup. No model ever runs these commands."""
import contextlib, fcntl, os, shutil, subprocess, tempfile, time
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


@contextlib.contextmanager
def repo_lock(timeout=30):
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
    try:
        yield
    finally:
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
    materialise it in the working tree. Runs in bin/turn begin, BEFORE the lead edits plan files."""
    if n < 2:
        os.makedirs(os.path.join(repo, "stage-1"), exist_ok=True)
        return None
    prev = git(repo, "rev-parse", f"HEAD:stage-{n-1}").stdout.strip()
    with repo_lock():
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
    restore_dir(repo, f"stage-{n}", "HEAD")
    return git(repo, "rev-parse", "HEAD").stdout.strip()


def stash_dir(repo, rel):
    src = os.path.join(repo, rel)
    if os.path.isdir(src) and os.listdir(src):
        dst = os.path.join(state_dir(), "stash", f"{int(time.time()*1000)}-{rel.replace('/', '_')}")
        shutil.copytree(src, dst)
        return dst
    return None


def restore_dir(repo, rel, treeish):
    """Make working-tree `rel` identical to `treeish:rel` (tracked + untracked replaced; a copy of
    the old content goes to $DF_STATE/stash/). Used for BUILD k=1 rollback and debris cleanup."""
    stash_dir(repo, rel)
    dst = os.path.join(repo, rel)
    shutil.rmtree(dst, ignore_errors=True)
    os.makedirs(dst, exist_ok=True)
    r = git(repo, "rev-parse", "--verify", "-q", f"{treeish}:{rel}", check=False)
    if r.returncode != 0:
        return                                        # nothing tracked there: empty dir
    tar = subprocess.run(["git", "-C", repo, "archive", "--format=tar", r.stdout.strip()], capture_output=True, check=True)
    subprocess.run(["tar", "-x", "-C", dst], input=tar.stdout, check=True)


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
