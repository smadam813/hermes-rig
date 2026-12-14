"""The only module that runs `gh`."""
import json
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping

Runner = Callable[[list[str], "str | None"], tuple[int, str, str]]  # (argv, stdin) -> (rc, stdout, stderr)

TIMEOUT_SECONDS = 60


class GitHubError(Exception):
    """A gh command failed; the message ends with the last 300 characters of stderr. Never holds the token."""


@dataclass(frozen=True)
class RepoInfo:
    default_branch: str
    protection: str      # "protected" | "unprotected" | "unknown"


def token(environ: "Mapping[str, str] | None" = None) -> str:
    """The token gh will use: GH_TOKEN, or else the one in $GH_CONFIG_DIR/hosts.yml. Hermes strips
    GH_TOKEN from its tool subprocesses, so the rig also writes it there at start (finding 12).
    "" when there is none."""
    env = os.environ if environ is None else environ
    value = env.get("GH_TOKEN") or ""
    if value or not env.get("GH_CONFIG_DIR"):
        return value
    try:
        text = (Path(env["GH_CONFIG_DIR"]) / "hosts.yml").read_text(encoding="utf-8")
    except OSError:
        return ""
    found = re.search(r"^\s*oauth_token:\s*(\S+)\s*$", text, re.MULTILINE)
    return found.group(1) if found else ""


def redact(text: str, environ: "Mapping[str, str] | None" = None) -> str:
    """Replace the token (see `token`) in text with ***; unchanged when there is no token."""
    value = token(environ)
    return text.replace(value, "***") if value else text


def same_repo(url: str, key: str) -> bool:
    """Is url github.com's repository key ("owner/name")? Any usual spelling, letter case ignored."""
    pattern = r"^(?:https?://(?:[^/@]+@)?|ssh://git@|git@)github\.com[:/]" + re.escape(key) + r"(?:\.git)?/?$"
    return re.match(pattern, url.strip(), re.IGNORECASE) is not None


def _subprocess_runner(argv: list[str], stdin: "str | None") -> tuple[int, str, str]:
    try:
        env = {**os.environ, "GH_PROMPT_DISABLED": "1"}   # gh fails rather than wait for a prompt
        p = subprocess.run(argv, input=stdin, stdin=None if stdin is not None else subprocess.DEVNULL,
                           capture_output=True, text=True, timeout=TIMEOUT_SECONDS, env=env)
    except FileNotFoundError as exc:
        return 127, "", str(exc)
    except subprocess.TimeoutExpired:
        return 124, "", f"timed out after {TIMEOUT_SECONDS} s"
    return p.returncode, p.stdout, p.stderr


class GitHub:
    def __init__(self, run: "Runner | None" = None, environ: "Mapping[str, str] | None" = None):
        self._run = run or _subprocess_runner
        self._environ = os.environ if environ is None else environ

    def _redact(self, text: str) -> str:
        return redact(text, self._environ)

    def _do(self, argv: list[str], stdin: "str | None" = None) -> str:
        rc, out, err = self._run(argv, stdin)
        if rc != 0:
            raise GitHubError(self._redact(f"`{' '.join(argv[:5])}` exited {rc}: {self._redact(err)[-300:]}"))
        return out

    def _json(self, argv: list[str]):
        out = self._do(argv)
        try:
            return json.loads(out)
        except ValueError as exc:
            raise GitHubError(self._redact(f"`{' '.join(argv[:5])}` printed no JSON: {self._redact(out)[-300:]}")) from exc

    def token_kind(self) -> str:
        value = token(self._environ)
        if value.startswith("github_pat_"):
            return "fine-grained"
        return "classic" if value else "none"

    def clone_url(self, key: str) -> str:
        return f"https://github.com/{key}.git"

    def repo_info(self, key: str) -> RepoInfo:
        repo = self._json(["gh", "api", f"repos/{key}"])
        branch = repo.get("default_branch") if isinstance(repo, dict) else None
        if not isinstance(branch, str) or not branch:
            raise GitHubError(f"`gh api repos/{key}` returned no default_branch")
        return RepoInfo(branch, self._protection(key, branch))

    def _protection(self, key: str, branch: str) -> str:
        try:
            flag = self._json(["gh", "api", f"repos/{key}/branches/{branch}"])
            rules = self._json(["gh", "api", f"repos/{key}/rules/branches/{branch}"])
        except GitHubError:
            return "unknown"
        if not isinstance(flag, dict) or not isinstance(flag.get("protected"), bool) or not isinstance(rules, list):
            return "unknown"
        return "protected" if flag["protected"] or rules else "unprotected"

    def find_pr(self, key: str, branch: str) -> "str | None":
        found = self._json(["gh", "pr", "list", "--repo", key, "--head", branch, "--state", "all",
                            "--json", "url", "--limit", "1"])
        if not isinstance(found, list):
            raise GitHubError("`gh pr list` printed unexpected output")
        if not found:
            return None
        url = found[0].get("url") if isinstance(found[0], dict) else None
        return url if isinstance(url, str) and url else None

    def create_pr(self, key: str, *, branch: str, base: str, title: str, body: str) -> str:
        out = self._do(["gh", "pr", "create", "--repo", key, "--head", branch, "--base", base,
                        "--title", title, "--body-file", "-"], body)
        lines = [line.strip() for line in out.splitlines() if line.strip()]
        if not lines:
            raise GitHubError("`gh pr create` printed no URL")
        return lines[-1]
