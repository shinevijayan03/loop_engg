"""Acceptance evidence for EVAL-1 through EVAL-5 from the build prompt."""

from __future__ import annotations

import threading
import time
from pathlib import Path

from streamlit.testing.v1 import AppTest

from src.agent_loop import AgentLoop, MockAgent
from src.context import ContextBudget
from src.harness import DeterministicHarness
from src.parser import LoopConfig, parse_markdown_config
from src.state_manager import StateManager

ROOT = Path(__file__).resolve().parents[1]


def test_eval_1_streamlit_app_renders_without_exception() -> None:
    app = AppTest.from_file(str(ROOT / "app.py"), default_timeout=20).run()
    assert not app.exception
    assert any("Build the loop" in item.value for item in app.markdown)
    assert app.button[0].label == "Start loop"


def test_eval_2_uploaded_markdown_updates_all_runtime_parameters() -> None:
    custom = """
    # Custom Harness
    ```json
    {
      "agent": {"provider": "custom_api", "final_answer_after": 7},
      "harness": {"timeout_seconds": 2.5, "max_retries": 4},
      "limits": {"max_loops": 9, "max_cost_usd": 1.5, "max_tokens": 3210},
      "context": {"compaction_every": 2, "tool_output_max_tokens": 123},
      "verifiers": [{"name": "compile", "command": ["python", "-m", "compileall", "src"]}],
      "human_escalation_triggers": [
        {"field": "risk", "operator": ">=", "value": 8, "message": "review"}
      ]
    }
    ```
    """
    config = parse_markdown_config(custom, source="uploaded.md")
    assert config.agent.provider == "custom_api"
    assert config.harness.timeout_seconds == 2.5
    assert config.harness.max_retries == 4
    assert config.limits.max_loops == 9
    assert config.limits.max_cost_usd == 1.5
    assert config.limits.max_tokens == 3210
    assert config.context.compaction_every == 2
    assert config.context.tool_output_max_tokens == 123
    assert config.verifiers[0].name == "compile"
    assert config.human_escalation_triggers[0].field == "risk"


def test_eval_3_real_timeout_is_retried_and_traced() -> None:
    config = LoopConfig.model_validate(
        {"harness": {"timeout_seconds": 0.02, "max_retries": 3, "retry_backoff_seconds": 0}}
    )
    harness = DeterministicHarness(config.harness)
    calls = 0
    lock = threading.Lock()

    def flaky_tool() -> str:
        nonlocal calls
        with lock:
            calls += 1
            current = calls
        if current == 1:
            time.sleep(0.08)
        return "recovered"

    assert harness.execute(flaky_tool, operation_name="simulated.tool") == "recovered"
    assert calls >= 2
    assert [trace.event for trace in harness.traces].count("attempt_failed") == 1
    assert harness.traces[-1].event == "attempt_succeeded"


def test_eval_4_context_compaction_replaces_raw_turns_with_smaller_summary() -> None:
    context = ContextBudget(compaction_every=2, max_tool_tokens=80)
    context.add_turn(1, "agent", "alpha beta gamma delta " * 80)
    context.add_turn(2, "tool", "observation evidence result " * 80)
    raw_tokens = context.active_tokens
    event = context.compact_if_due(2)
    assert event is not None
    assert not context.turns
    assert context.running_history
    assert context.active_tokens < raw_tokens
    assert event.raw_tokens_before == raw_tokens
    assert event.summary_tokens_after == context.active_tokens


def _config_for_loop(**overrides: object) -> LoopConfig:
    base: dict = {
        "agent": {"provider": "mock", "final_answer_after": 99},
        "harness": {"timeout_seconds": 1, "max_retries": 1, "retry_backoff_seconds": 0},
        "limits": {"max_loops": 2, "max_cost_usd": 1, "max_tokens": 10000},
        "context": {"compaction_every": 1, "tool_output_max_tokens": 100},
        "verifiers": [],
        "human_escalation_triggers": [],
    }
    base.update(overrides)
    return LoopConfig.model_validate(base)


def test_eval_5_max_loops_halts_and_persists_reviewable_state(tmp_path: Path) -> None:
    config = _config_for_loop()
    state_path = tmp_path / ".orchestrator" / "state.json"
    result = AgentLoop(
        config,
        adapter=MockAgent(final_after=99),
        cwd=tmp_path,
        state_manager=StateManager(state_path),
    ).run("bounded task")
    assert result.status.value == "HALTED"
    assert result.iterations == 2
    assert "MAX_LOOPS" in result.reason
    assert state_path.exists()


def test_eval_5_policy_trigger_escalates_with_modal_payload(tmp_path: Path) -> None:
    config = _config_for_loop(
        human_escalation_triggers=[
            {
                "field": "refund_amount",
                "operator": ">",
                "value": 100,
                "message": "Developer approval required",
            }
        ]
    )
    result = AgentLoop(
        config,
        adapter=MockAgent(final_after=99),
        cwd=tmp_path,
        state_manager=StateManager(tmp_path / ".orchestrator" / "state.json"),
    ).run("Issue a refund of $150 to the customer")
    assert result.status.value == "ESCALATED"
    assert result.pending_escalation is not None
    assert result.pending_escalation["actual_value"] == 150
