import asyncio
import os
import time
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from app.context.workspace import WorkspaceManager, validate_clone_url


@pytest.mark.parametrize(
    "valid_url",
    [
        "https://github.com/owner/repo",
        "https://github.com/owner/repo.git",
        "https://github.com/my-org/my_repo.v2.git",
        "https://github.com/FastAPI/fastapi",
    ],
)
def test_validate_clone_url_accepts_github_https(valid_url: str):
    assert validate_clone_url(valid_url) == valid_url


@pytest.mark.parametrize(
    "bad_url",
    [
        "",
        "   ",
        "http://github.com/owner/repo.git",
        "ssh://git@github.com/owner/repo.git",
        "git@github.com:owner/repo.git",
        "file:///etc/passwd",
        "https://evil.com/owner/repo.git",
        "https://github.com.evil.com/owner/repo.git",
        "https://user:pass@github.com/owner/repo.git",
        "https://github.com/owner/repo.git?ref=main",
        "https://github.com/owner/repo.git#readme",
        "https://github.com/owner/repo/",
        "https://github.com/../repo.git",
        "https://github.com/owner/..",
        "https://github.com/owner/repo..git",
        "https://github.com/owner/repo.git;rm -rf /",
        "https://github.com/owner/repo.git\n",
        " https://github.com/owner/repo.git",
        "https://github.com/owner/repo.git --upload-pack=evil",
        "https://github.com/only-owner",
    ],
)
def test_validate_clone_url_rejects_unsafe_urls(bad_url: str):
    with pytest.raises(ValueError):
        validate_clone_url(bad_url)


@pytest.mark.parametrize(
    "bad_thread_id",
    [
        "",
        ".",
        "..",
        "../escape",
        "a/b",
        r"a\b",
        "thread..id",
        "thread\x00id",
        "thread id",
        "C:\\Windows",
    ],
)
def test_safe_thread_dir_rejects_traversal(tmp_path: Path, bad_thread_id: str):
    mgr = WorkspaceManager(base_dir=tmp_path)
    with pytest.raises(ValueError):
        mgr._safe_thread_dir(bad_thread_id)


def test_safe_thread_dir_stays_inside_base_dir(tmp_path: Path):
    mgr = WorkspaceManager(base_dir=tmp_path)
    resolved = mgr._safe_thread_dir("pr-thread_123.abc")
    assert resolved.resolve().is_relative_to(tmp_path.resolve())
    assert resolved.resolve() != tmp_path.resolve()


@pytest.mark.asyncio
async def test_ensure_repo_is_idempotent_when_git_exists(tmp_path: Path):
    mgr = WorkspaceManager(base_dir=tmp_path)
    repo_dir = tmp_path / "thread-1"
    (repo_dir / ".git").mkdir(parents=True)

    with patch("app.context.workspace.asyncio.create_subprocess_exec") as mock_exec:
        result = await mgr.ensure_repo(
            thread_id="thread-1",
            clone_url="https://github.com/owner/repo.git",
            head_sha="abcdef1234567890",
        )

    assert result == repo_dir.resolve()
    mock_exec.assert_not_called()


def _make_mock_proc(returncode: int = 0, stdout: bytes = b"", stderr: bytes = b"") -> AsyncMock:
    proc = AsyncMock()
    proc.returncode = returncode
    proc.communicate = AsyncMock(return_value=(stdout, stderr))
    proc.kill = lambda: None
    proc.wait = AsyncMock(return_value=returncode)
    return proc


@pytest.mark.asyncio
async def test_ensure_repo_runs_shallow_clone_and_checkout_head_sha(tmp_path: Path):
    mgr = WorkspaceManager(base_dir=tmp_path)
    recorded_cmds: list[tuple[str, ...]] = []
    recorded_envs: list[dict[str, str] | None] = []

    async def fake_exec(*args, **kwargs):
        recorded_cmds.append(args)
        recorded_envs.append(kwargs.get("env"))
        # Simulate git clone creating .git directory
        if args[0] == "git" and "clone" in args:
            target = Path(args[-1])
            (target / ".git").mkdir(parents=True, exist_ok=True)
        return _make_mock_proc(returncode=0)

    hardening = (
        "-c",
        "credential.helper=",
        "-c",
        "core.symlinks=false",
        "-c",
        f"core.hooksPath={os.devnull}",
    )
    head_sha = "0123456789abcdef"
    with patch("app.context.workspace.asyncio.create_subprocess_exec", side_effect=fake_exec):
        result = await mgr.ensure_repo(
            thread_id="thread-clone",
            clone_url="https://github.com/owner/repo.git",
            head_sha=head_sha,
            timeout_sec=15.0,
        )

    target_dir = str((tmp_path / "thread-clone").resolve())
    assert result == Path(target_dir)
    assert len(recorded_cmds) == 3
    assert recorded_cmds[0] == (
        "git",
        *hardening,
        "clone",
        "--depth",
        "1",
        "--no-tags",
        "--",
        "https://github.com/owner/repo.git",
        target_dir,
    )
    assert recorded_cmds[1] == (
        "git",
        *hardening,
        "-C",
        target_dir,
        "fetch",
        "--depth",
        "1",
        "origin",
        head_sha,
    )
    assert recorded_cmds[2] == (
        "git",
        *hardening,
        "-C",
        target_dir,
        "checkout",
        "--detach",
        "FETCH_HEAD",
    )
    for env in recorded_envs:
        assert env is not None
        assert env.get("GIT_TERMINAL_PROMPT") == "0"


@pytest.mark.asyncio
async def test_ensure_repo_rejects_invalid_head_sha_before_clone(tmp_path: Path):
    mgr = WorkspaceManager(base_dir=tmp_path)
    with patch("app.context.workspace.asyncio.create_subprocess_exec") as mock_exec:
        with pytest.raises(ValueError, match="head_sha"):
            await mgr.ensure_repo(
                thread_id="thread-bad-sha",
                clone_url="https://github.com/owner/repo.git",
                head_sha="--upload-pack=evil",
            )
    mock_exec.assert_not_called()


@pytest.mark.asyncio
async def test_ensure_repo_cleans_up_partial_dir_on_timeout(tmp_path: Path):
    mgr = WorkspaceManager(base_dir=tmp_path)
    killed = False

    def kill_fn():
        nonlocal killed
        killed = True

    async def fake_exec(*args, **kwargs):
        target = Path(args[-1])
        target.mkdir(parents=True, exist_ok=True)
        (target / "partial.txt").write_text("incomplete", encoding="utf-8")

        proc = AsyncMock()
        proc.returncode = None
        proc.kill = kill_fn
        proc.wait = AsyncMock(return_value=-9)

        async def slow_communicate():
            await asyncio.sleep(5)
            return b"", b""

        proc.communicate = slow_communicate
        return proc

    with patch("app.context.workspace.asyncio.create_subprocess_exec", side_effect=fake_exec):
        with pytest.raises(RuntimeError, match="timed out"):
            await mgr.ensure_repo(
                thread_id="thread-timeout",
                clone_url="https://github.com/owner/repo.git",
                timeout_sec=0.05,
            )

    assert killed is True
    assert not (tmp_path / "thread-timeout").exists()


@pytest.mark.asyncio
async def test_ensure_repo_cleans_up_partial_dir_on_git_failure(tmp_path: Path):
    mgr = WorkspaceManager(base_dir=tmp_path)

    async def fake_exec(*args, **kwargs):
        if "clone" in args:
            target = Path(args[-1])
            target.mkdir(parents=True, exist_ok=True)
            (target / ".git").mkdir(parents=True, exist_ok=True)
            return _make_mock_proc(returncode=0)
        return _make_mock_proc(returncode=128, stderr=b"fatal: couldn't find remote ref")

    with patch("app.context.workspace.asyncio.create_subprocess_exec", side_effect=fake_exec):
        with pytest.raises(RuntimeError, match="fetch"):
            await mgr.ensure_repo(
                thread_id="thread-fail",
                clone_url="https://github.com/owner/repo.git",
                head_sha="deadbeef",
            )

    assert not (tmp_path / "thread-fail").exists()


def test_cleanup_removes_only_target_thread(tmp_path: Path):
    mgr = WorkspaceManager(base_dir=tmp_path)
    target = tmp_path / "thread-a"
    other = tmp_path / "thread-b"
    target.mkdir()
    other.mkdir()
    (target / "file.py").write_text("x = 1", encoding="utf-8")

    mgr.cleanup("thread-a")
    assert not target.exists()
    assert other.exists()

    # Cleaning a non-existent thread is a safe no-op
    mgr.cleanup("thread-does-not-exist")


def test_cleanup_stale_removes_only_old_directories(tmp_path: Path):
    mgr = WorkspaceManager(base_dir=tmp_path)
    old_dir = tmp_path / "old-thread"
    fresh_dir = tmp_path / "fresh-thread"
    old_dir.mkdir()
    fresh_dir.mkdir()
    (old_dir / "data.txt").write_text("stale", encoding="utf-8")

    now = time.time()
    os.utime(old_dir, (now - 7200, now - 7200))
    os.utime(fresh_dir, (now, now))

    removed = mgr.cleanup_stale(max_age_seconds=3600)
    assert removed == 1
    assert not old_dir.exists()
    assert fresh_dir.exists()


def test_cleanup_stale_missing_base_dir_returns_zero(tmp_path: Path):
    mgr = WorkspaceManager(base_dir=tmp_path / "nonexistent")
    assert mgr.cleanup_stale() == 0
