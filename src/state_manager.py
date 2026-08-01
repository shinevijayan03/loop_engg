"""Atomic persistence for external orchestrator memory and run evidence."""

from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class StateManager:
    def __init__(self, path: str | Path = ".orchestrator/state.json") -> None:
        self.path = Path(path)

    def load(self) -> dict[str, Any]:
        if not self.path.exists():
            return {}
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}

    def save(self, state: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            **state,
            "persisted_at": datetime.now(timezone.utc).isoformat(),
        }
        handle, temporary_name = tempfile.mkstemp(
            prefix="state-", suffix=".json.tmp", dir=self.path.parent
        )
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as stream:
                json.dump(payload, stream, indent=2, ensure_ascii=False, default=str)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary_name, self.path)
        finally:
            if os.path.exists(temporary_name):
                os.unlink(temporary_name)

    def record_review(self, decision: str, guidance: str = "") -> None:
        state = self.load()
        state["human_review"] = {"decision": decision, "guidance": guidance}
        self.save(state)
