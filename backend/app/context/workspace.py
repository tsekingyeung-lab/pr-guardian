import asyncio
import os
import re
import shutil
import stat
import tempfile
import time
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit

DEFAULT_WORKSPACE_DIR = Path(tempfile.gettempdir()) / "pr-guardian-repos"

_CLONE_URL_RE = re.compile(
    r"^https://github\.com/"
    r"([A-Za-z0-9][A-Za-z0-9._-]{0,99})/"
    r"([A-Za-z0-9][A-Za-z0-9._-]{0,99}?)"
    r"(?:\.git)?\Z"
)
_THREAD_ID_RE = re.compile(r"^[A-Za-z0-9_-][A-Za-z0-9._-]{0,127}\Z")
_HEAD_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,40}\Z")


def validate_clone_url(clone_url: str) -> str:
    """Strictly validate a GitHub HTTPS clone URL to prevent SSRF and injection."""
    if not isinstance(clone_url, str) or not clone_url:
        raise ValueError("Clone URL must be a non-empty string.")
    if re.search(r"\s", clone_url):
        raise ValueError("Clone URL must not contain whitespace.")

    parsed = urlsplit(clone_url)
    if (
        parsed.scheme != "https"
        or parsed.hostname != "github.com"
        or parsed.port is not None
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError(f"Unsupported or unsafe clone URL: {clone_url!r}")

    match = _CLONE_URL_RE.match(clone_url)
    if not match:
        raise ValueError(f"Clone URL must match https://github.com/<owner>/<repo>(.git)?: {clone_url!r}")

    owner, repo = match.group(1), match.group(2)
    if ".." in owner or ".." in repo or owner.endswith(".") or repo.endswith("."):
        raise ValueError(f"Clone URL contains invalid path segments: {clone_url!r}")

    return clone_url


def _validate_head_sha(head_sha: str) -> str:
    if not isinstance(head_sha, str) or not _HEAD_SHA_RE.match(head_sha):
        raise ValueError(f"Invalid head_sha (expected 7-40 hex chars): {head_sha!r}")
    return head_sha


def _remove_readonly(func: Callable, path: str, _exc_info: object) -> None:
    """Clear read-only bit (common for .git pack files on Windows) and retry removal."""
    try:
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
        func(path)
    except OSError:
        pass


def _safe_rmtree(path: Path) -> None:
    if path.exists():
        shutil.rmtree(path, onerror=_remove_readonly)


class WorkspaceManager:
    """Manages shallow, isolated per-thread Git repository checkouts."""

    def __init__(self, base_dir: Path | None = None) -> None:
        self.base_dir = Path(base_dir) if base_dir is not None else DEFAULT_WORKSPACE_DIR

    def _safe_thread_dir(self, thread_id: str) -> Path:
        if not isinstance(thread_id, str) or not thread_id:
            raise ValueError("thread_id must be a non-empty string.")
        if "/" in thread_id or "\\" in thread_id or "\x00" in thread_id or ".." in thread_id:
            raise ValueError(f"Invalid thread_id (path traversal detected): {thread_id!r}")
        if not _THREAD_ID_RE.match(thread_id) or thread_id in {".", ".."}:
            raise ValueError(f"Invalid thread_id characters: {thread_id!r}")

        base_resolved = self.base_dir.resolve()
        candidate = (base_resolved / thread_id).resolve()
        if candidate == base_resolved or not candidate.is_relative_to(base_resolved):
            raise ValueError(f"Resolved thread directory escapes base_dir: {thread_id!r}")
        return candidate

    async def _run_git(self, args: list[str], timeout_sec: float, step_label: str) -> None:
        hardening_args = (
            "-c",
            "credential.helper=",
            "-c",
            "core.symlinks=false",
            "-c",
            f"core.hooksPath={os.devnull}",
        )
        env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
        proc = await asyncio.create_subprocess_exec(
            "git",
            *hardening_args,
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
        )
        try:
            _stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout_sec)
        except TimeoutError as exc:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            try:
                await proc.wait()
            except ProcessLookupError:
                pass
            raise RuntimeError(f"git {step_label} timed out after {timeout_sec}s.") from exc

        if proc.returncode != 0:
            err_text = (stderr or b"").decode("utf-8", errors="replace").strip()
            snippet = err_text[:500] if err_text else f"exit code {proc.returncode}"
            raise RuntimeError(f"git {step_label} failed: {snippet}")

    async def ensure_repo(
        self,
        thread_id: str,
        clone_url: str,
        head_sha: str | None = None,
        timeout_sec: float = 60.0,
    ) -> Path:
        """Ensure a shallow checkout exists for thread_id, returning its path."""
        repo_dir = self._safe_thread_dir(thread_id)
        if (repo_dir / ".git").exists():
            return repo_dir

        validated_url = validate_clone_url(clone_url)
        validated_sha = _validate_head_sha(head_sha) if head_sha is not None else None

        self.base_dir.mkdir(parents=True, exist_ok=True)
        if repo_dir.exists():
            _safe_rmtree(repo_dir)

        try:
            await self._run_git(
                ["clone", "--depth", "1", "--no-tags", "--", validated_url, str(repo_dir)],
                timeout_sec=timeout_sec,
                step_label="clone",
            )
            if validated_sha is not None:
                await self._run_git(
                    ["-C", str(repo_dir), "fetch", "--depth", "1", "origin", validated_sha],
                    timeout_sec=timeout_sec,
                    step_label="fetch",
                )
                await self._run_git(
                    ["-C", str(repo_dir), "checkout", "--detach", "FETCH_HEAD"],
                    timeout_sec=timeout_sec,
                    step_label="checkout",
                )
        except Exception as exc:
            _safe_rmtree(repo_dir)
            if isinstance(exc, RuntimeError):
                raise
            raise RuntimeError(f"Failed to prepare repository workspace: {exc}") from exc

        return repo_dir

    def cleanup(self, thread_id: str) -> None:
        """Safely delete the workspace directory for a single thread."""
        repo_dir = self._safe_thread_dir(thread_id)
        _safe_rmtree(repo_dir)

    def cleanup_stale(self, max_age_seconds: int = 3600) -> int:
        """Remove workspace subdirectories older than max_age_seconds."""
        if not self.base_dir.exists():
            return 0

        base_resolved = self.base_dir.resolve()
        now = time.time()
        removed = 0

        for entry in list(self.base_dir.iterdir()):
            try:
                if entry.is_symlink() or not entry.is_dir():
                    continue
                resolved = entry.resolve()
                if resolved == base_resolved or not resolved.is_relative_to(base_resolved):
                    continue
                age = now - entry.stat().st_mtime
                if age > max_age_seconds:
                    _safe_rmtree(resolved)
                    if not resolved.exists():
                        removed += 1
            except OSError:
                continue

        return removed
