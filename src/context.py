"""Active-context budgeting and deterministic history compaction."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from .harness import estimate_tokens, truncate_to_tokens


@dataclass
class ContextTurn:
    iteration: int
    role: str
    content: str
    tokens: int


@dataclass
class CompactionEvent:
    iteration: int
    raw_tokens_before: int
    summary_tokens_after: int
    turns_compacted: int


class ContextBudget:
    def __init__(self, *, compaction_every: int, max_tool_tokens: int) -> None:
        self.compaction_every = compaction_every
        self.max_tool_tokens = max_tool_tokens
        self.turns: list[ContextTurn] = []
        self.running_history = ""
        self.cumulative_tokens = 0
        self.active_token_history: list[int] = []
        self.compactions: list[CompactionEvent] = []

    @property
    def active_tokens(self) -> int:
        return estimate_tokens(self.running_history) + sum(turn.tokens for turn in self.turns)

    def add_turn(self, iteration: int, role: str, content: str) -> ContextTurn:
        tokens = estimate_tokens(content)
        turn = ContextTurn(iteration=iteration, role=role, content=content, tokens=tokens)
        self.turns.append(turn)
        self.cumulative_tokens += tokens
        self.active_token_history.append(self.active_tokens)
        return turn

    def add_tool_result(self, iteration: int, content: str) -> tuple[ContextTurn, bool]:
        filtered, truncated = truncate_to_tokens(content, self.max_tool_tokens)
        return self.add_turn(iteration, "tool", filtered), truncated

    def compact_if_due(self, iteration: int) -> CompactionEvent | None:
        if iteration % self.compaction_every != 0 or not self.turns:
            return None

        before = self.active_tokens
        fragments: list[str] = []
        if self.running_history:
            previous, _ = truncate_to_tokens(self.running_history, 80)
            fragments.append(f"Earlier history: {previous}")
        for turn in self.turns:
            excerpt, _ = truncate_to_tokens(turn.content.replace("\n", " "), 24)
            fragments.append(f"i{turn.iteration} {turn.role}: {excerpt}")
        combined = " | ".join(fragments)
        # A compacted block is bounded independently of original history size.
        summary, _ = truncate_to_tokens(combined, max(40, self.max_tool_tokens // 2))
        compacted_count = len(self.turns)
        self.running_history = summary
        self.turns.clear()
        after = self.active_tokens
        event = CompactionEvent(
            iteration=iteration,
            raw_tokens_before=before,
            summary_tokens_after=after,
            turns_compacted=compacted_count,
        )
        self.compactions.append(event)
        self.active_token_history.append(after)
        return event

    def snapshot(self) -> dict[str, Any]:
        return {
            "running_history": self.running_history,
            "turns": [asdict(turn) for turn in self.turns],
            "cumulative_tokens": self.cumulative_tokens,
            "active_tokens": self.active_tokens,
            "active_token_history": list(self.active_token_history),
            "compactions": [asdict(event) for event in self.compactions],
        }
