from __future__ import annotations

import asyncio
import re
import shutil
import tempfile
import uuid
from pathlib import Path
from typing import Literal, Protocol

from app.workflow.state import (
    SANDBOX_ERROR_LOG_MAX_CHARS,
    SandboxCheckStep,
    SandboxResult,
)

_STEP_START_RE = re.compile(r"^===STEP:(git_apply|ruff|pytest):START===$")
_STEP_EXIT_RE = re.compile(r"^===STEP:(git_apply|ruff|pytest):EXIT=(SKIPPED|-?\d+)===$")
_MISSING_MODULE_RE = re.compile(
    r"(?:ModuleNotFoundError|ImportError):\s*No module named\s+['\"]?([A-Za-z0-9_.\-]+)['\"]?"
)

_StepName = Literal["git_apply", "ruff", "pytest"]


class SandboxRunner(Protocol):
    async def verify_patch(
        self,
        repo_dir: Path,
        unified_diff: str,
        related_tests: list[str] | None = None,
        modified_files: list[str] | None = None,
    ) -> SandboxResult:
        ...


def _truncate_tail(text: str, max_chars: int = SANDBOX_ERROR_LOG_MAX_CHARS) -> str:
    if len(text) <= max_chars:
        return text
    return text[-max_chars:]


def _parse_steps(output: str) -> list[SandboxCheckStep]:
    steps: list[SandboxCheckStep] = []
    current_step: _StepName | None = None
    buffer: list[str] = []

    for line in output.splitlines():
        start_match = _STEP_START_RE.match(line.strip())
        if start_match:
            current_step = start_match.group(1)  # type: ignore[assignment]
            buffer = []
            continue

        exit_match = _STEP_EXIT_RE.match(line.strip())
        if exit_match:
            name: _StepName = exit_match.group(1)  # type: ignore[assignment]
            code_token = exit_match.group(2)
            step_output = "\n".join(buffer).strip() if current_step == name else ""
            if code_token == "SKIPPED":
                steps.append(
                    SandboxCheckStep(
                        name=name,
                        status="skipped",
                        exit_code=None,
                        output=step_output,
                    )
                )
            else:
                exit_code = int(code_token)
                if name == "pytest" and exit_code == 5:
                    status = "passed_no_tests"
                elif exit_code == 0:
                    status = "passed"
                else:
                    status = "failed"
                steps.append(
                    SandboxCheckStep(
                        name=name,
                        status=status,
                        exit_code=exit_code,
                        output=step_output,
                    )
                )
            current_step = None
            buffer = []
            continue

        if current_step is not None:
            buffer.append(line)

    return steps


def _interpret_result(combined_output: str, process_rc: int) -> SandboxResult:
    steps = _parse_steps(combined_output)
    step_map = {step.name: step for step in steps}
    logs = _truncate_tail(combined_output)

    git_step = step_map.get("git_apply")
    ruff_step = step_map.get("ruff")
    pytest_step = step_map.get("pytest")

    if git_step is None:
        return SandboxResult(
            status="failed",
            attempts=1,
            steps=steps,
            logs=logs,
            message=f"Sandbox verification exited without step markers (exit code {process_rc}).",
        )

    if git_step.status == "failed":
        return SandboxResult(
            status="failed",
            attempts=1,
            steps=steps,
            logs=logs,
            message="Patch failed to apply cleanly inside sandbox.",
        )

    if ruff_step is not None and ruff_step.status == "failed":
        return SandboxResult(
            status="failed",
            attempts=1,
            steps=steps,
            logs=logs,
            message="Ruff static check failed inside sandbox.",
        )

    if pytest_step is not None and pytest_step.status == "failed":
        match = _MISSING_MODULE_RE.search(pytest_step.output)
        if match:
            missing_mod = match.group(1)
            return SandboxResult(
                status="missing_dependency",
                attempts=1,
                steps=steps,
                logs=logs,
                missing_module=missing_mod,
                message=f"Sandbox is missing Python dependency '{missing_mod}'.",
            )
        return SandboxResult(
            status="failed",
            attempts=1,
            steps=steps,
            logs=logs,
            message=f"Pytest failed inside sandbox (exit code {pytest_step.exit_code}).",
        )

    if pytest_step is not None and pytest_step.status == "passed_no_tests":
        return SandboxResult(
            status="passed_no_tests",
            attempts=1,
            steps=steps,
            logs=logs,
            message="Patch applied cleanly; pytest collected no tests.",
        )

    if (
        process_rc == 0
        and git_step.status == "passed"
        and all(step.status in ("passed", "skipped") for step in steps)
    ):
        return SandboxResult(
            status="passed",
            attempts=1,
            steps=steps,
            logs=logs,
            message="Patch passed sandbox verification.",
        )

    return SandboxResult(
        status="failed",
        attempts=1,
        steps=steps,
        logs=logs,
        message=f"Sandbox verification failed (exit code {process_rc}).",
    )


class DockerSandboxRunner:
    """Runs patch verification inside an isolated Docker container."""

    def __init__(
        self,
        image: str = "pr-guardian-sandbox:py312",
        timeout_sec: float = 60.0,
        memory_limit: str = "512m",
        cpus: str = "1.0",
        pids_limit: str = "128",
        docker_check_timeout_sec: float = 5.0,
    ) -> None:
        self.image = image
        self.timeout_sec = timeout_sec
        self.memory_limit = memory_limit
        self.cpus = cpus
        self.pids_limit = pids_limit
        self.docker_check_timeout_sec = docker_check_timeout_sec

    async def _run_docker_check(self, *args: str) -> bool:
        try:
            proc = await asyncio.create_subprocess_exec(
                "docker",
                *args,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except OSError:
            return False

        try:
            await asyncio.wait_for(
                proc.communicate(), timeout=self.docker_check_timeout_sec
            )
        except (asyncio.TimeoutError, OSError):
            try:
                proc.kill()
                await proc.wait()
            except OSError:
                pass
            return False

        return proc.returncode == 0

    async def _is_docker_available(self) -> bool:
        return await self._run_docker_check(
            "info", "--format", "{{.ServerVersion}}"
        )

    async def _is_image_available(self) -> bool:
        return await self._run_docker_check("image", "inspect", self.image)

    async def _force_remove_container(self, container_name: str) -> None:
        try:
            rm_proc = await asyncio.create_subprocess_exec(
                "docker",
                "rm",
                "-f",
                container_name,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            await asyncio.wait_for(rm_proc.communicate(), timeout=10.0)
        except (asyncio.TimeoutError, OSError):
            pass

    def _build_docker_run_cmd(
        self,
        container_name: str,
        repo_dir: Path,
        patch_dir: Path,
        modified_files: list[str] | None,
    ) -> list[str]:
        return [
            "docker",
            "run",
            "--rm",
            "--name",
            container_name,
            "--network",
            "none",
            "--read-only",
            "--tmpfs",
            "/work:rw,size=256m",
            "--tmpfs",
            "/tmp:rw,size=64m",
            "--memory",
            self.memory_limit,
            "--cpus",
            self.cpus,
            "--pids-limit",
            self.pids_limit,
            "-v",
            f"{repo_dir.resolve()}:/repo:ro",
            "-v",
            f"{patch_dir.resolve()}:/patch:ro",
            "-e",
            f"MODIFIED_PY_FILES={' '.join(modified_files or [])}",
            # Use --entrypoint so verify.sh runs with $# == 0 and honors /patch/related_tests.txt.
            "--entrypoint",
            "/usr/local/bin/verify.sh",
            self.image,
        ]

    async def verify_patch(
        self,
        repo_dir: Path,
        unified_diff: str,
        related_tests: list[str] | None = None,
        modified_files: list[str] | None = None,
    ) -> SandboxResult:
        if not await self._is_docker_available():
            return SandboxResult(
                status="sandbox_unavailable",
                attempts=0,
                message="Docker daemon is not running; patch was not verified in a sandbox.",
            )

        if not await self._is_image_available():
            return SandboxResult(
                status="sandbox_unavailable",
                attempts=0,
                message=(
                    f"Sandbox Docker image '{self.image}' is not available locally; "
                    "patch was not verified in a sandbox."
                ),
            )

        patch_dir = Path(tempfile.mkdtemp(prefix="pr-guardian-patch-"))
        container_name = f"pr-guardian-sbx-{uuid.uuid4().hex[:12]}"
        try:
            patch_file = patch_dir / "fix.patch"
            with patch_file.open("w", encoding="utf-8", newline="\n") as fh:
                fh.write(unified_diff)

            if related_tests:
                tests_file = patch_dir / "related_tests.txt"
                with tests_file.open("w", encoding="utf-8", newline="\n") as fh:
                    for test_path in related_tests:
                        if test_path and "\n" not in test_path and "\r" not in test_path:
                            fh.write(f"{test_path}\n")

            cmd = self._build_docker_run_cmd(
                container_name=container_name,
                repo_dir=Path(repo_dir),
                patch_dir=patch_dir,
                modified_files=modified_files,
            )

            try:
                proc = await asyncio.create_subprocess_exec(
                    *cmd,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
            except OSError as exc:
                return SandboxResult(
                    status="sandbox_unavailable",
                    attempts=0,
                    message=f"Docker could not be started: {exc}",
                )

            try:
                stdout_bytes, stderr_bytes = await asyncio.wait_for(
                    proc.communicate(), timeout=self.timeout_sec
                )
            except asyncio.TimeoutError:
                try:
                    proc.kill()
                    await proc.wait()
                except OSError:
                    pass
                await self._force_remove_container(container_name)
                return SandboxResult(
                    status="failed",
                    attempts=1,
                    logs="",
                    message="Sandbox verification timed out.",
                )
            except asyncio.CancelledError:
                try:
                    proc.kill()
                    await proc.wait()
                except OSError:
                    pass
                await self._force_remove_container(container_name)
                raise

            stdout_text = (stdout_bytes or b"").decode("utf-8", errors="replace")
            stderr_text = (stderr_bytes or b"").decode("utf-8", errors="replace")
            if stdout_text and stderr_text:
                combined = f"{stdout_text.rstrip()}\n{stderr_text.rstrip()}"
            else:
                combined = (stdout_text or stderr_text).strip()

            rc = proc.returncode if proc.returncode is not None else 1
            return _interpret_result(combined, rc)
        finally:
            shutil.rmtree(patch_dir, ignore_errors=True)
