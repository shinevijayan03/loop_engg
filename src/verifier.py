"""Safe subprocess verifiers and human escalation rule evaluation."""

from __future__ import annotations

import os
import re
import subprocess
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Iterable

from .harness import GuardrailViolation
from .parser import HumanEscalationTrigger, VerifierConfig


@dataclass(frozen=True)
class VerificationResult:
    name: str
    command: list[str]
    passed: bool
    return_code: int | None
    duration_seconds: float
    stdout: str
    stderr: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class VerifierCommandPolicy:
    ALLOWED_EXECUTABLES = {"python", "python.exe", "py", "pytest", "pytest.exe", "ruff", "flake8", "mypy"}
    ALLOWED_PYTHON_MODULES = {"pytest", "compileall", "ruff", "flake8", "mypy"}
    SHELL_METACHARACTERS = re.compile(r"[;&|><`]|\$\(")

    def validate(self, command: list[str]) -> None:
        if not command:
            raise GuardrailViolation("Verifier command is empty")
        executable = Path(command[0]).name.casefold()
        if executable not in self.ALLOWED_EXECUTABLES:
            raise GuardrailViolation(f"Verifier executable is not allow-listed: {command[0]!r}")
        if any(self.SHELL_METACHARACTERS.search(part) for part in command):
            raise GuardrailViolation("Shell metacharacters are forbidden in verifier commands")
        if executable in {"python", "python.exe", "py"} and "-c" in command:
            raise GuardrailViolation("Inline Python is forbidden in verifier commands")
        if "-m" in command:
            index = command.index("-m")
            if index + 1 >= len(command) or command[index + 1] not in self.ALLOWED_PYTHON_MODULES:
                raise GuardrailViolation("Python verifier module is not allow-listed")


class AutomatedVerifier:
    def __init__(self, *, cwd: str | Path, policy: VerifierCommandPolicy | None = None) -> None:
        self.cwd = Path(cwd).resolve()
        self.policy = policy or VerifierCommandPolicy()

    def run_one(self, config: VerifierConfig) -> VerificationResult:
        self.policy.validate(config.command)
        started = time.monotonic()
        try:
            completed = subprocess.run(
                config.command,
                cwd=self.cwd,
                text=True,
                capture_output=True,
                timeout=config.timeout_seconds,
                shell=False,
                check=False,
                env={**os.environ, "PYTHONIOENCODING": "utf-8"},
            )
            return VerificationResult(
                name=config.name,
                command=config.command,
                passed=completed.returncode == 0,
                return_code=completed.returncode,
                duration_seconds=time.monotonic() - started,
                stdout=completed.stdout[-6000:],
                stderr=completed.stderr[-6000:],
            )
        except subprocess.TimeoutExpired as exc:
            return VerificationResult(
                name=config.name,
                command=config.command,
                passed=False,
                return_code=None,
                duration_seconds=time.monotonic() - started,
                stdout=(exc.stdout or "")[-6000:],
                stderr=((exc.stderr or "") + f"\nVerifier timed out after {config.timeout_seconds}s")[-6000:],
            )

    def run_all(self, configs: Iterable[VerifierConfig]) -> list[VerificationResult]:
        return [self.run_one(config) for config in configs]


def _compare(actual: Any, operator: str, expected: Any) -> bool:
    if operator == "contains":
        return str(expected).casefold() in str(actual).casefold()
    if operator == "==":
        return actual == expected
    if operator == "!=":
        return actual != expected
    try:
        left, right = float(actual), float(expected)
    except (TypeError, ValueError):
        return False
    return {
        ">": left > right,
        ">=": left >= right,
        "<": left < right,
        "<=": left <= right,
    }[operator]


def find_escalation(
    facts: dict[str, Any], triggers: Iterable[HumanEscalationTrigger]
) -> HumanEscalationTrigger | None:
    for trigger in triggers:
        if trigger.field in facts and _compare(facts[trigger.field], trigger.operator, trigger.value):
            return trigger
    return None
