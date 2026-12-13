"""The only module that runs git: scratch repositories and per-run worktrees."""
import subprocess
from pathlib import Path

IDENTITY = ["-c", "user.name=open-factory", "-c", "user.email=open-factory@localhost"]


class RepoError(Exception):
    pass


def _git(*args: str) -> str:
    try:
        p = subprocess.run(["git", *args], capture_output=True, text=True, timeout=120)
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        raise RepoError(f"git {args[0] if args else ''} could not run: {exc}") from exc
    if p.returncode != 0:
        raise RepoError(f"git {' '.join(args[:4])} failed: {p.stderr.strip()[-300:]}")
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


def add_worktree(repo: Path, dest: Path, branch: str) -> None:
    repo, dest = Path(repo), Path(dest)
    if (dest / ".git").exists():
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    exists = subprocess.run(["git", "-C", str(repo), "show-ref", "--verify", "--quiet", f"refs/heads/{branch}"],
                            capture_output=True).returncode == 0
    if exists:
        _git("-C", str(repo), "worktree", "add", str(dest), branch)
    else:
        _git("-C", str(repo), "worktree", "add", "-b", branch, str(dest))
