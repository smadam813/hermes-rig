"""The only module that runs git: scratch repositories, clones of real ones (clone, fetch, push) and per-run worktrees."""
import fcntl
import os
import re
import subprocess
from pathlib import Path

IDENTITY = ["-c", "user.name=open-factory", "-c", "user.email=open-factory@localhost"]
CLONE_TIMEOUT = 900   # seconds: a first clone of a medium repository outlasts git's usual 120
FETCH_LOCK = "open-factory-fetch.lock"   # in the clone's .git folder: one fetch at a time per clone


class RepoError(Exception):
    pass


def _strip_credentials(text: str) -> str:
    """Replace the user:password of any URL in text with ***, so a credential never reaches a message."""
    return re.sub(r"://[^/@\s]+@", "://***@", text)


def _git(*args: str, network: bool = False, timeout: int = 120) -> str:
    """Run git. A network call never waits for a prompt: with GIT_TERMINAL_PROMPT=0 it fails instead."""
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"} if network else None
    try:
        p = subprocess.run(["git", *args], capture_output=True, text=True, timeout=timeout, env=env)
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        raise RepoError(f"git {args[0] if args else ''} could not run: {exc}") from exc
    if p.returncode != 0:
        raise RepoError(f"git {' '.join(args[:4])} failed: {_strip_credentials(p.stderr.strip())[-300:]}")
    return p.stdout


def ensure_repo(path: Path) -> bool:
    """Create a repository with one empty commit on main if path has none. True when created."""
    path = Path(path)
    if (path / ".git").exists():
        return False
    path.mkdir(parents=True, exist_ok=True)
    _git("init", "-b", "main", str(path))
    _git(*IDENTITY, "-C", str(path), "commit", "--allow-empty", "-m", "Initial commit")
    return True


def origin_url(path: Path) -> str | None:
    """Origin's URL, or None when path is not itself a repository's top folder or has no origin."""
    path = Path(path)
    if not (path / ".git").exists():
        return None
    try:
        return _git("-C", str(path), "remote", "get-url", "origin").strip() or None
    except RepoError:
        return None


def clone(url: str, path: Path) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    _git("clone", url, str(path), network=True, timeout=CLONE_TIMEOUT)


def fetch(path: Path) -> None:
    """Fetch origin with --prune, then re-read origin's HEAD so a renamed default branch is followed.
    Holds a lock on the clone while it does, so two runs starting at once (from different processes)
    never race for git's ref locks; the second waits for the first."""
    try:
        fd = os.open(Path(path) / ".git" / FETCH_LOCK, os.O_RDWR | os.O_CREAT, 0o600)
    except OSError as exc:
        raise RepoError(f"git fetch could not run: {path} is not a clone ({exc})") from exc
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        _git("-C", str(path), "fetch", "--prune", "origin", network=True)
        _git("-C", str(path), "remote", "set-head", "origin", "--auto", network=True)
    finally:
        os.close(fd)   # releases the lock


def has_origin_branches(path: Path) -> bool:
    """Whether the clone at path holds any branch fetched from origin (no network). False for a clone of an
    empty repository."""
    return bool(_git("-C", str(path), "for-each-ref", "--count=1", "refs/remotes/origin/").strip())


def default_branch(path: Path) -> str:
    """Origin's default branch as of the last fetch (no network)."""
    ref = _git("-C", str(path), "symbolic-ref", "--short", "refs/remotes/origin/HEAD").strip()
    return ref.removeprefix("origin/")


def rev(path: Path, ref: str) -> str:
    return _git("-C", str(path), "rev-parse", "--verify", f"{ref}^{{commit}}").strip()


def commits_since(path: Path, base_sha: str, branch: str) -> int:
    return int(_git("-C", str(path), "rev-list", "--count", f"{base_sha}..{branch}").strip())


def dirty(worktree: Path) -> bool:
    """True when the worktree has uncommitted or untracked changes."""
    return bool(_git("-C", str(worktree), "status", "--porcelain").strip())


def push(path: Path, branch: str) -> None:
    """Push one branch to origin. Never forced: a branch that moved on the remote is refused."""
    _git("-C", str(path), "push", "origin", f"refs/heads/{branch}:refs/heads/{branch}", network=True)


def add_worktree(repo: Path, dest: Path, branch: str, start: str | None = None) -> None:
    repo, dest = Path(repo), Path(dest)
    if (dest / ".git").exists():
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    exists = subprocess.run(["git", "-C", str(repo), "show-ref", "--verify", "--quiet", f"refs/heads/{branch}"],
                            capture_output=True).returncode == 0
    if exists:
        _git("-C", str(repo), "worktree", "add", str(dest), branch)
    else:
        _git("-C", str(repo), "worktree", "add", "-b", branch, str(dest), *([start] if start else []))
