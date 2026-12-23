from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import patch

import pytest

from app.sandbox.runner import DockerSandboxRunner
from app.workflow.state import SANDBOX_ERROR_LOG_MAX_CHARS


class _FakeProcess:
    def __init__(
        self,
        returncode: int = 0,
        stdout: bytes = b"",
        stderr: bytes = b"",
        timeout_on_communicate: bool = False,
    ) -> None:
        self.returncode = returncode
        self._stdout = stdout
        self._stderr = stderr
        self._timeout = timeout_on_communicate
        self.killed = False
        self.waited = False

    async def communicate(self) -> tuple[bytes, bytes]:
        if self._timeout:
            await asyncio.sleep(5)
        return self._stdout, self._stderr

    def kill(self) -> None:
        self.killed = True

    async def wait(self) -> int:
        self.waited = True
        return self.returncode


def _make_subprocess_stub(responses: list[_FakeProcess | Exception]):
    calls: list[tuple[str, ...]] = []

    async def _fake_exec(*args, **kwargs):
        calls.append(tuple(str(a) for a in args))
        if not responses:
            raise AssertionError(f"Unexpected subprocess call: {args}")
        item = responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    return calls, _fake_exec


def _ready_checks() -> list[_FakeProcess]:
    return [
        _FakeProcess(returncode=0, stdout=b"27.0.0\n"),
        _FakeProcess(returncode=0, stdout=b"[]\n"),
    ]


@pytest.mark.asyncio
async def test_docker_unavailable_returns_without_running(tmp_path: Path) -> None:
    calls, fake_exec = _make_subprocess_stub(
        [_FakeProcess(returncode=1, stderr=b"Cannot connect to Docker daemon")]
    )
    runner = DockerSandboxRunner()

    with patch("app.sandbox.runner.asyncio.create_subprocess_exec", side_effect=fake_exec):
        result = await runner.verify_patch(tmp_path, "--- a/x.py\n+++ b/x.py\n")

    assert result.status == "sandbox_unavailable"
    assert result.attempts == 0
    assert "not running" in result.message
    assert len(calls) == 1
    assert calls[0][:3] == ("docker", "info", "--format")


@pytest.mark.asyncio
async def test_docker_missing_binary_returns_unavailable(tmp_path: Path) -> None:
    calls, fake_exec = _make_subprocess_stub([FileNotFoundError("docker")])
    runner = DockerSandboxRunner()

    with patch("app.sandbox.runner.asyncio.create_subprocess_exec", side_effect=fake_exec):
        result = await runner.verify_patch(tmp_path, "diff")

    assert result.status == "sandbox_unavailable"
    assert result.attempts == 0
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_missing_sandbox_image_returns_unavailable_without_running(
    tmp_path: Path,
) -> None:
    calls, fake_exec = _make_subprocess_stub(
        [
            _FakeProcess(returncode=0, stdout=b"27.0.0\n"),
            _FakeProcess(returncode=1, stderr=b"Error: No such image: pr-guardian-sandbox:py312"),
        ]
    )
    runner = DockerSandboxRunner()

    with patch("app.sandbox.runner.asyncio.create_subprocess_exec", side_effect=fake_exec):
        result = await runner.verify_patch(tmp_path, "diff")

    assert result.status == "sandbox_unavailable"
    assert result.attempts == 0
    assert "pr-guardian-sandbox:py312" in result.message
    assert len(calls) == 2
    assert calls[0][:3] == ("docker", "info", "--format")
    assert calls[1] == ("docker", "image", "inspect", "pr-guardian-sandbox:py312")


@pytest.mark.asyncio
async def test_docker_run_uses_strict_isolation_flags_and_cleans_patch_dir(
    tmp_path: Path,
) -> None:
    observed_patch_dir: list[Path] = []
    stdout = (
        "===STEP:git_apply:START===\n"
        "===STEP:git_apply:EXIT=0===\n"
        "===STEP:ruff:START===\n"
        "All checks passed!\n"
        "===STEP:ruff:EXIT=0===\n"
        "===STEP:pytest:START===\n"
        "1 passed in 0.05s\n"
        "===STEP:pytest:EXIT=0===\n"
    ).encode("utf-8")

    calls: list[tuple[str, ...]] = []

    async def _fake_exec(*args, **kwargs):
        cmd = tuple(str(a) for a in args)
        calls.append(cmd)
        if cmd[1] == "info":
            return _FakeProcess(returncode=0, stdout=b"27.0.0\n")
        if cmd[1:3] == ("image", "inspect"):
            return _FakeProcess(returncode=0, stdout=b"[]\n")
        if cmd[1] == "run":
            for i, tok in enumerate(cmd):
                if tok == "-v" and cmd[i + 1].endswith(":/patch:ro"):
                    patch_dir = Path(cmd[i + 1].split(":/patch:ro")[0])
                    observed_patch_dir.append(patch_dir)
                    assert (patch_dir / "fix.patch").read_text(encoding="utf-8") == "patch-content\n"
                    assert (patch_dir / "related_tests.txt").read_text(encoding="utf-8") == (
                        "tests/my folder/test_a.py\ntests/test_b.py\n"
                    )
            return _FakeProcess(returncode=0, stdout=stdout)
        raise AssertionError(f"Unexpected call: {cmd}")

    runner = DockerSandboxRunner(
        image="custom-sandbox:py312",
        memory_limit="256m",
        cpus="0.5",
        pids_limit="64",
    )
    with patch("app.sandbox.runner.asyncio.create_subprocess_exec", side_effect=_fake_exec):
        result = await runner.verify_patch(
            repo_dir=tmp_path,
            unified_diff="patch-content\n",
            related_tests=["tests/my folder/test_a.py", "tests/test_b.py"],
            modified_files=["app/a.py"],
        )

    assert result.status == "passed"
    assert len(calls) == 3
    assert calls[1] == ("docker", "image", "inspect", "custom-sandbox:py312")
    run_cmd = list(calls[2])

    assert run_cmd[:3] == ["docker", "run", "--rm"]
    assert "--read-only" in run_cmd
    assert run_cmd[run_cmd.index("--network") + 1] == "none"
    assert run_cmd[run_cmd.index("--tmpfs") + 1] == "/work:rw,size=256m"
    assert "/tmp:rw,size=64m" in run_cmd
    assert run_cmd[run_cmd.index("--memory") + 1] == "256m"
    assert run_cmd[run_cmd.index("--cpus") + 1] == "0.5"
    assert run_cmd[run_cmd.index("--pids-limit") + 1] == "64"
    assert f"{tmp_path.resolve()}:/repo:ro" in run_cmd
    assert any(tok.endswith(":/patch:ro") for tok in run_cmd)
    assert not any(tok.startswith("RELATED_TESTS=") for tok in run_cmd)
    assert "MODIFIED_PY_FILES=app/a.py" in run_cmd
    assert run_cmd[run_cmd.index("--entrypoint") + 1] == "/usr/local/bin/verify.sh"
    assert run_cmd[-1] == "custom-sandbox:py312"

    assert len(observed_patch_dir) == 1
    assert not observed_patch_dir[0].exists()


@pytest.mark.asyncio
async def test_happy_pass_all_steps_zero(tmp_path: Path) -> None:
    stdout = (
        "===STEP:git_apply:START===\n"
        "===STEP:git_apply:EXIT=0===\n"
        "===STEP:ruff:START===\n"
        "All checks passed!\n"
        "===STEP:ruff:EXIT=0===\n"
        "===STEP:pytest:START===\n"
        "3 passed in 0.12s\n"
        "===STEP:pytest:EXIT=0===\n"
    ).encode("utf-8")

    _, fake_exec = _make_subprocess_stub(
        [*_ready_checks(), _FakeProcess(returncode=0, stdout=stdout)]
    )
    runner = DockerSandboxRunner()
    with patch("app.sandbox.runner.asyncio.create_subprocess_exec", side_effect=fake_exec):
        result = await runner.verify_patch(tmp_path, "diff")

    assert result.status == "passed"
    assert result.attempts == 1
    assert [(s.name, s.status, s.exit_code) for s in result.steps] == [
        ("git_apply", "passed", 0),
        ("ruff", "passed", 0),
        ("pytest", "passed", 0),
    ]


@pytest.mark.asyncio
async def test_git_apply_failure(tmp_path: Path) -> None:
    stdout = (
        "===STEP:git_apply:START===\n"
        "error: patch failed: app/main.py:10\n"
        "===STEP:git_apply:EXIT=1===\n"
        "===STEP:ruff:EXIT=SKIPPED===\n"
        "===STEP:pytest:EXIT=SKIPPED===\n"
    ).encode("utf-8")

    _, fake_exec = _make_subprocess_stub(
        [*_ready_checks(), _FakeProcess(returncode=1, stdout=stdout)]
    )
    runner = DockerSandboxRunner()
    with patch("app.sandbox.runner.asyncio.create_subprocess_exec", side_effect=fake_exec):
        result = await runner.verify_patch(tmp_path, "bad diff")

    assert result.status == "failed"
    assert result.attempts == 1
    assert [(s.name, s.status, s.exit_code) for s in result.steps] == [
        ("git_apply", "failed", 1),
        ("ruff", "skipped", None),
        ("pytest", "skipped", None),
    ]
    assert "patch failed" in result.steps[0].output


@pytest.mark.asyncio
async def test_ruff_failure(tmp_path: Path) -> None:
    stdout = (
        "===STEP:git_apply:START===\n"
        "===STEP:git_apply:EXIT=0===\n"
        "===STEP:ruff:START===\n"
        "app/main.py:12:5: F821 Undefined name 'foo'\n"
        "===STEP:ruff:EXIT=1===\n"
        "===STEP:pytest:EXIT=SKIPPED===\n"
    ).encode("utf-8")

    _, fake_exec = _make_subprocess_stub(
        [*_ready_checks(), _FakeProcess(returncode=1, stdout=stdout)]
    )
    runner = DockerSandboxRunner()
    with patch("app.sandbox.runner.asyncio.create_subprocess_exec", side_effect=fake_exec):
        result = await runner.verify_patch(tmp_path, "diff")

    assert result.status == "failed"
    assert [(s.name, s.status, s.exit_code) for s in result.steps] == [
        ("git_apply", "passed", 0),
        ("ruff", "failed", 1),
        ("pytest", "skipped", None),
    ]


@pytest.mark.asyncio
async def test_pytest_exit_5_returns_passed_no_tests(tmp_path: Path) -> None:
    stdout = (
        "===STEP:git_apply:START===\n"
        "===STEP:git_apply:EXIT=0===\n"
        "===STEP:ruff:START===\n"
        "===STEP:ruff:EXIT=SKIPPED===\n"
        "===STEP:pytest:START===\n"
        "no tests ran in 0.01s\n"
        "===STEP:pytest:EXIT=5===\n"
    ).encode("utf-8")

    _, fake_exec = _make_subprocess_stub(
        [*_ready_checks(), _FakeProcess(returncode=5, stdout=stdout)]
    )
    runner = DockerSandboxRunner()
    with patch("app.sandbox.runner.asyncio.create_subprocess_exec", side_effect=fake_exec):
        result = await runner.verify_patch(tmp_path, "diff")

    assert result.status == "passed_no_tests"
    assert result.steps[2].name == "pytest"
    assert result.steps[2].status == "passed_no_tests"
    assert result.steps[2].exit_code == 5


@pytest.mark.asyncio
async def test_missing_dependency_module_not_found(tmp_path: Path) -> None:
    stdout = (
        "===STEP:git_apply:START===\n"
        "===STEP:git_apply:EXIT=0===\n"
        "===STEP:ruff:START===\n"
        "===STEP:ruff:EXIT=0===\n"
        "===STEP:pytest:START===\n"
        "E   ModuleNotFoundError: No module named 'boto3'\n"
        "===STEP:pytest:EXIT=2===\n"
    ).encode("utf-8")

    _, fake_exec = _make_subprocess_stub(
        [*_ready_checks(), _FakeProcess(returncode=2, stdout=stdout)]
    )
    runner = DockerSandboxRunner()
    with patch("app.sandbox.runner.asyncio.create_subprocess_exec", side_effect=fake_exec):
        result = await runner.verify_patch(tmp_path, "diff")

    assert result.status == "missing_dependency"
    assert result.missing_module == "boto3"
    assert result.steps[2].status == "failed"
    assert result.steps[2].exit_code == 2


@pytest.mark.asyncio
async def test_container_timeout_kills_container(tmp_path: Path) -> None:
    run_proc = _FakeProcess(returncode=-9, timeout_on_communicate=True)
    calls, fake_exec = _make_subprocess_stub(
        [
            *_ready_checks(),
            run_proc,
            _FakeProcess(returncode=0, stdout=b""),
        ]
    )
    runner = DockerSandboxRunner(timeout_sec=0.05)

    with patch("app.sandbox.runner.asyncio.create_subprocess_exec", side_effect=fake_exec):
        result = await runner.verify_patch(tmp_path, "diff")

    assert result.status == "failed"
    assert result.attempts == 1
    assert result.message == "Sandbox verification timed out."
    assert run_proc.killed is True
    assert len(calls) == 4
    assert calls[3][:3] == ("docker", "rm", "-f")
    run_name = calls[2][calls[2].index("--name") + 1]
    assert calls[3][3] == run_name


@pytest.mark.asyncio
async def test_container_cancelled_kills_and_removes_container(tmp_path: Path) -> None:
    observed_patch_dir: list[Path] = []

    class _CancellableProcess(_FakeProcess):
        async def communicate(self) -> tuple[bytes, bytes]:
            raise asyncio.CancelledError()

    run_proc = _CancellableProcess(returncode=-9)
    calls: list[tuple[str, ...]] = []

    async def _fake_exec(*args, **kwargs):
        cmd = tuple(str(a) for a in args)
        calls.append(cmd)
        if cmd[1] == "info":
            return _FakeProcess(returncode=0, stdout=b"27.0.0\n")
        if cmd[1:3] == ("image", "inspect"):
            return _FakeProcess(returncode=0, stdout=b"[]\n")
        if cmd[1] == "run":
            for i, tok in enumerate(cmd):
                if tok == "-v" and cmd[i + 1].endswith(":/patch:ro"):
                    observed_patch_dir.append(Path(cmd[i + 1].split(":/patch:ro")[0]))
            return run_proc
        if cmd[1:3] == ("rm", "-f"):
            return _FakeProcess(returncode=0, stdout=b"")
        raise AssertionError(f"Unexpected call: {cmd}")

    runner = DockerSandboxRunner()
    with patch("app.sandbox.runner.asyncio.create_subprocess_exec", side_effect=_fake_exec):
        with pytest.raises(asyncio.CancelledError):
            await runner.verify_patch(tmp_path, "diff")

    assert run_proc.killed is True
    assert len(calls) == 4
    assert calls[3][:3] == ("docker", "rm", "-f")
    run_name = calls[2][calls[2].index("--name") + 1]
    assert calls[3][3] == run_name
    assert len(observed_patch_dir) == 1
    assert not observed_patch_dir[0].exists()


def test_verify_sh_guards_option_injection_and_reads_related_tests_file() -> None:
    verify_sh = Path(__file__).resolve().parents[2] / "sandbox" / "verify.sh"
    raw = verify_sh.read_bytes()
    assert b"\r" not in raw, "sandbox/verify.sh must use LF line endings"
    text = raw.decode("utf-8")
    assert 'ruff check --select E9,F63,F7,F82 -- "${EXISTING_PY[@]}"' in text
    assert 'python -m pytest -q --maxfail=3 -- "${TEST_TARGETS[@]}"' in text
    assert "/patch/related_tests.txt" in text
    assert 'read -r -a RAW_TESTS' not in text


@pytest.mark.asyncio
async def test_logs_truncated_to_tail_limit(tmp_path: Path) -> None:
    big_prefix = "X" * 6_000
    tail_marker = "FINAL_FAILURE_TAIL"
    stdout = (
        "===STEP:git_apply:START===\n"
        "===STEP:git_apply:EXIT=0===\n"
        "===STEP:ruff:START===\n"
        "===STEP:ruff:EXIT=0===\n"
        "===STEP:pytest:START===\n"
        f"{big_prefix}\n"
        f"{tail_marker}\n"
        "===STEP:pytest:EXIT=1===\n"
    ).encode("utf-8")

    _, fake_exec = _make_subprocess_stub(
        [*_ready_checks(), _FakeProcess(returncode=1, stdout=stdout)]
    )
    runner = DockerSandboxRunner()
    with patch("app.sandbox.runner.asyncio.create_subprocess_exec", side_effect=fake_exec):
        result = await runner.verify_patch(tmp_path, "diff")

    assert result.status == "failed"
    assert len(result.logs) == SANDBOX_ERROR_LOG_MAX_CHARS
    assert result.logs.endswith("===STEP:pytest:EXIT=1===")
    assert tail_marker in result.logs
    assert result.logs.startswith("X")
