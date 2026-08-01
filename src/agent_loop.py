"""Act -> Observe -> Verify -> Retry/Exit deterministic state machine."""

from __future__ import annotations

import json
import re
import subprocess
import threading
import urllib.request
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Protocol

from .context import ContextBudget
from .harness import DeterministicHarness, HarnessTrace, normalize_tool_payload
from .parser import LoopConfig
from .state_manager import StateManager
from .verifier import AutomatedVerifier, find_escalation


class LoopStatus(str, Enum):
    IDLE = "IDLE"
    RUNNING = "RUNNING"
    SUCCESS = "SUCCESS"
    ESCALATED = "ESCALATED"
    HALTED = "HALTED"
    FAILED = "FAILED"


@dataclass
class AgentOutput:
    content: str
    token_count: int
    cost_usd: float
    tool_output: Any = ""
    facts: dict[str, Any] = field(default_factory=dict)


class AgentAdapter(Protocol):
    def act(self, task: str, context: dict[str, Any], iteration: int) -> AgentOutput: ...


class MockAgent:
    """Deterministic adapter used for local review and evals."""

    def __init__(self, *, final_after: int = 2) -> None:
        self.final_after = final_after

    def act(self, task: str, context: dict[str, Any], iteration: int) -> AgentOutput:
        facts: dict[str, Any] = {}
        refund = re.search(r"refund\D{0,20}\$?\s*(\d+(?:\.\d+)?)", task, re.IGNORECASE)
        if refund:
            facts["refund_amount"] = float(refund.group(1))
        if iteration >= self.final_after:
            content = "<final_answer>Mock agent completed the requested task.</final_answer>"
        else:
            content = json.dumps({"iteration": iteration, "action": "inspect", "task": task[:120]})
        return AgentOutput(
            content=content,
            token_count=max(20, len(content.split()) * 2),
            cost_usd=0.001,
            tool_output={"observation": f"Mock observation for iteration {iteration}"},
            facts=facts,
        )


class ClaudeCodeAgent:
    def __init__(self, command: str, timeout_seconds: float) -> None:
        self.command = command
        self.timeout_seconds = timeout_seconds

    def act(self, task: str, context: dict[str, Any], iteration: int) -> AgentOutput:
        prompt = f"Task: {task}\nIteration: {iteration}\nContext: {json.dumps(context, default=str)}"
        completed = subprocess.run(
            [self.command, "-p", prompt],
            text=True,
            capture_output=True,
            timeout=self.timeout_seconds,
            shell=False,
            check=False,
        )
        if completed.returncode != 0:
            raise RuntimeError(completed.stderr.strip() or "Claude Code command failed")
        content = completed.stdout.strip()
        return AgentOutput(content=content, token_count=max(1, len(content) // 4), cost_usd=0.0)


class CustomAPIAgent:
    def __init__(self, endpoint: str, timeout_seconds: float) -> None:
        self.endpoint = endpoint
        self.timeout_seconds = timeout_seconds

    def act(self, task: str, context: dict[str, Any], iteration: int) -> AgentOutput:
        body = json.dumps({"task": task, "context": context, "iteration": iteration}).encode()
        request = urllib.request.Request(
            self.endpoint, data=body, headers={"Content-Type": "application/json"}, method="POST"
        )
        with urllib.request.urlopen(request, timeout=self.timeout_seconds) as response:
            payload = json.loads(response.read().decode("utf-8"))
        return AgentOutput(
            content=str(payload.get("content", "")),
            token_count=int(payload.get("token_count", 0)),
            cost_usd=float(payload.get("cost_usd", 0.0)),
            tool_output=payload.get("tool_output", ""),
            facts=dict(payload.get("facts", {})),
        )


@dataclass(frozen=True)
class LoopTrace:
    timestamp: str
    iteration: int
    phase: str
    status: str
    message: str
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class LoopResult:
    status: LoopStatus
    reason: str
    iterations: int
    cumulative_cost_usd: float
    cumulative_tokens: int
    active_context_tokens: int
    token_history: list[int]
    traces: list[dict[str, Any]]
    verifier_results: list[dict[str, Any]]
    pending_escalation: dict[str, Any] | None = None

    @property
    def status_line(self) -> str:
        return f"[STATUS: {self.status.value}] {self.reason}"

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["status"] = self.status.value
        payload["status_line"] = self.status_line
        return payload


class AgentLoop:
    def __init__(
        self,
        config: LoopConfig,
        *,
        adapter: AgentAdapter,
        cwd: str | Path = ".",
        state_manager: StateManager | None = None,
        event_callback: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.config = config
        self.adapter = adapter
        self.cwd = Path(cwd).resolve()
        self.state_manager = state_manager or StateManager(self.cwd / ".orchestrator" / "state.json")
        self.event_callback = event_callback
        self.traces: list[LoopTrace] = []
        self.context = ContextBudget(
            compaction_every=config.context.compaction_every,
            max_tool_tokens=config.context.tool_output_max_tokens,
        )
        self.harness = DeterministicHarness(config.harness, trace_callback=self._harness_event)
        self.verifier = AutomatedVerifier(cwd=self.cwd)

    def _harness_event(self, trace: HarnessTrace) -> None:
        self._emit(0, "ACT", trace.event.upper(), trace.message, {"attempt": trace.attempt})

    def _emit(
        self,
        iteration: int,
        phase: str,
        status: str,
        message: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        event = LoopTrace(
            timestamp=datetime.now(timezone.utc).isoformat(),
            iteration=iteration,
            phase=phase,
            status=status,
            message=message,
            details=details or {},
        )
        self.traces.append(event)
        if self.event_callback:
            self.event_callback(event.to_dict())

    def _finish(
        self,
        status: LoopStatus,
        reason: str,
        iteration: int,
        cost: float,
        tokens: int,
        verifier_results: list[dict[str, Any]],
        pending: dict[str, Any] | None = None,
    ) -> LoopResult:
        result = LoopResult(
            status=status,
            reason=reason,
            iterations=iteration,
            cumulative_cost_usd=cost,
            cumulative_tokens=tokens,
            active_context_tokens=self.context.active_tokens,
            token_history=list(self.context.active_token_history),
            traces=[trace.to_dict() for trace in self.traces],
            verifier_results=verifier_results,
            pending_escalation=pending,
        )
        self.state_manager.save({"last_run": result.to_dict(), "context": self.context.snapshot()})
        return result

    def run(self, task: str, *, stop_event: threading.Event | None = None) -> LoopResult:
        stop_event = stop_event or threading.Event()
        cumulative_cost = 0.0
        cumulative_tokens = 0
        verifier_results: list[dict[str, Any]] = []
        self._emit(0, "LOOP", "STARTED", "Deterministic agent loop started")

        for iteration in range(1, self.config.limits.max_loops + 1):
            if stop_event.is_set():
                self._emit(iteration, "EXIT", "HALTED", "Emergency stop requested")
                return self._finish(
                    LoopStatus.HALTED, "Emergency stop requested", iteration - 1,
                    cumulative_cost, cumulative_tokens, verifier_results,
                )

            self._emit(iteration, "ACT", "RUNNING", "Agent operation started")
            try:
                output = self.harness.execute(
                    lambda: self.adapter.act(task, self.context.snapshot(), iteration),
                    operation_name="agent.act",
                )
            except Exception as exc:
                self._emit(iteration, "RETRY", "FAILED", str(exc))
                if iteration == self.config.limits.max_loops:
                    return self._finish(
                        LoopStatus.FAILED, f"Agent operation failed: {exc}", iteration,
                        cumulative_cost, cumulative_tokens, verifier_results,
                    )
                continue

            cumulative_cost += output.cost_usd
            cumulative_tokens += output.token_count
            self.context.add_turn(iteration, "agent", output.content)
            normalized, truncated = normalize_tool_payload(
                output.tool_output, self.config.context.tool_output_max_tokens
            )
            if normalized:
                self.context.add_tool_result(iteration, normalized)
            self._emit(
                iteration,
                "OBSERVE",
                "COMPLETE",
                "Agent output captured and payload-filtered",
                {"payload_truncated": truncated, "active_tokens": self.context.active_tokens},
            )

            if cumulative_cost > self.config.limits.max_cost_usd:
                reason = f"Cost limit exceeded (${cumulative_cost:.4f} > ${self.config.limits.max_cost_usd:.4f})"
                self._emit(iteration, "EXIT", "ESCALATED", reason)
                return self._finish(
                    LoopStatus.ESCALATED, reason, iteration, cumulative_cost,
                    cumulative_tokens, verifier_results,
                )
            if cumulative_tokens > self.config.limits.max_tokens:
                reason = f"Token limit exceeded ({cumulative_tokens} > {self.config.limits.max_tokens})"
                self._emit(iteration, "EXIT", "ESCALATED", reason)
                return self._finish(
                    LoopStatus.ESCALATED, reason, iteration, cumulative_cost,
                    cumulative_tokens, verifier_results,
                )

            trigger = find_escalation(output.facts, self.config.human_escalation_triggers)
            if trigger:
                pending = trigger.model_dump() | {"actual_value": output.facts[trigger.field]}
                self._emit(iteration, "VERIFY", "ESCALATED", trigger.message, pending)
                return self._finish(
                    LoopStatus.ESCALATED, trigger.message, iteration, cumulative_cost,
                    cumulative_tokens, verifier_results, pending,
                )

            if "<final_answer>" in output.content and "</final_answer>" in output.content:
                self._emit(iteration, "EXIT", "SUCCESS", "Deterministic final-answer signal received")
                return self._finish(
                    LoopStatus.SUCCESS, "Deterministic <final_answer> signal received", iteration,
                    cumulative_cost, cumulative_tokens, verifier_results,
                )

            self._emit(iteration, "VERIFY", "RUNNING", "Automated verifier suite started")
            results = self.verifier.run_all(self.config.verifiers)
            verifier_results = [result.to_dict() for result in results]
            all_passed = bool(results) and all(result.passed for result in results)
            self._emit(
                iteration,
                "VERIFY",
                "PASSED" if all_passed else "FAILED",
                f"{sum(result.passed for result in results)}/{len(results)} verifiers passed",
            )
            if all_passed:
                self._emit(iteration, "EXIT", "SUCCESS", "All automated verifiers passed")
                return self._finish(
                    LoopStatus.SUCCESS, "All automated verifiers passed", iteration,
                    cumulative_cost, cumulative_tokens, verifier_results,
                )

            compaction = self.context.compact_if_due(iteration)
            if compaction:
                self._emit(
                    iteration,
                    "OBSERVE",
                    "COMPACTED",
                    f"Context compacted from {compaction.raw_tokens_before} to "
                    f"{compaction.summary_tokens_after} active tokens",
                    asdict(compaction),
                )

            if iteration < self.config.limits.max_loops:
                self._emit(iteration, "RETRY", "SCHEDULED", "Verifier did not pass; next iteration scheduled")

        reason = f"MAX_LOOPS reached ({self.config.limits.max_loops})"
        self._emit(self.config.limits.max_loops, "EXIT", "HALTED", reason)
        return self._finish(
            LoopStatus.HALTED, reason, self.config.limits.max_loops,
            cumulative_cost, cumulative_tokens, verifier_results,
        )


def build_adapter(config: LoopConfig) -> AgentAdapter:
    if config.agent.provider == "mock":
        return MockAgent(final_after=config.agent.final_answer_after)
    if config.agent.provider == "claude_code":
        return ClaudeCodeAgent(config.agent.command, config.harness.timeout_seconds)
    return CustomAPIAgent(config.agent.custom_api_url, config.harness.timeout_seconds)
