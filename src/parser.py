"""Parse the Markdown-owned harness contract into validated models."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Literal

import markdown
from pydantic import BaseModel, Field, ValidationError, field_validator


class ConfigError(ValueError):
    """Raised when a Markdown configuration cannot be validated."""


class AgentConfig(BaseModel):
    provider: Literal["mock", "claude_code", "custom_api"] = "mock"
    command: str = "claude"
    custom_api_url: str = "http://127.0.0.1:9000/act"
    final_answer_after: int = Field(default=2, ge=1, le=100)


class HarnessConfig(BaseModel):
    timeout_seconds: float = Field(default=15.0, gt=0, le=600)
    max_retries: int = Field(default=3, ge=1, le=10)
    retry_backoff_seconds: float = Field(default=0.25, ge=0, le=30)
    blocked_command_patterns: list[str] = Field(
        default_factory=lambda: ["rm -rf", "Remove-Item -Recurse", "shutdown", "format "]
    )


class LimitConfig(BaseModel):
    max_loops: int = Field(default=5, ge=1, le=100)
    max_cost_usd: float = Field(default=0.25, gt=0, le=10000)
    max_tokens: int = Field(default=8000, ge=1, le=10_000_000)


class ContextConfig(BaseModel):
    compaction_every: int = Field(default=3, ge=1, le=100)
    tool_output_max_tokens: int = Field(default=500, ge=10, le=100_000)


class VerifierConfig(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    command: list[str] = Field(min_length=1)
    timeout_seconds: float = Field(default=60.0, gt=0, le=1800)

    @field_validator("command")
    @classmethod
    def command_parts_must_be_nonempty(cls, value: list[str]) -> list[str]:
        if any(not str(part).strip() for part in value):
            raise ValueError("command arguments cannot be empty")
        return [str(part) for part in value]


class HumanEscalationTrigger(BaseModel):
    field: str = Field(min_length=1, max_length=120)
    operator: Literal[">", ">=", "<", "<=", "==", "!=", "contains"]
    value: Any
    message: str = Field(min_length=1, max_length=500)


class LoopConfig(BaseModel):
    agent: AgentConfig = Field(default_factory=AgentConfig)
    harness: HarnessConfig = Field(default_factory=HarnessConfig)
    limits: LimitConfig = Field(default_factory=LimitConfig)
    context: ContextConfig = Field(default_factory=ContextConfig)
    verifiers: list[VerifierConfig] = Field(default_factory=list)
    human_escalation_triggers: list[HumanEscalationTrigger] = Field(default_factory=list)


_JSON_FENCE = re.compile(r"```json\s*(\{.*?\})\s*```", re.IGNORECASE | re.DOTALL)


def parse_markdown_config(text: str, *, source: str = "<memory>") -> LoopConfig:
    """Extract and validate the JSON contract embedded in a Markdown file.

    Markdown remains the only configuration artifact. JSON is used inside a
    fenced block so the contract is deterministic, portable, and easy for both
    people and Pydantic to audit.
    """

    if not text or not text.strip():
        raise ConfigError(f"{source}: configuration is empty")

    # Render once so malformed/non-Markdown input is rejected consistently by
    # the declared Markdown dependency before structured extraction.
    rendered = markdown.markdown(text, extensions=["fenced_code"])
    if not rendered.strip():
        raise ConfigError(f"{source}: configuration has no Markdown content")

    match = _JSON_FENCE.search(text)
    if not match:
        raise ConfigError(f"{source}: expected one fenced ```json configuration object")

    try:
        payload = json.loads(match.group(1))
    except json.JSONDecodeError as exc:
        raise ConfigError(
            f"{source}: invalid JSON at line {exc.lineno}, column {exc.colno}: {exc.msg}"
        ) from exc

    try:
        return LoopConfig.model_validate(payload)
    except ValidationError as exc:
        raise ConfigError(f"{source}: configuration validation failed: {exc}") from exc


def load_config(path: str | Path) -> LoopConfig:
    config_path = Path(path)
    try:
        text = config_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"Unable to read {config_path}: {exc}") from exc
    return parse_markdown_config(text, source=str(config_path))
