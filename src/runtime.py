"""Thread-safe controller used by Streamlit's rerun execution model."""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Any

from .agent_loop import AgentLoop


@dataclass
class RunController:
    stop_event: threading.Event = field(default_factory=threading.Event)
    lock: threading.Lock = field(default_factory=threading.Lock)
    events: list[dict[str, Any]] = field(default_factory=list)
    result: dict[str, Any] | None = None
    error: str | None = None
    running: bool = False

    def add_event(self, event: dict[str, Any]) -> None:
        with self.lock:
            self.events.append(event)

    def snapshot(self) -> tuple[list[dict[str, Any]], dict[str, Any] | None, str | None, bool]:
        with self.lock:
            return list(self.events), self.result, self.error, self.running

    def start(self, loop: AgentLoop, task: str) -> None:
        with self.lock:
            if self.running:
                raise RuntimeError("A loop is already running")
            self.running = True
            self.result = None
            self.error = None
            self.events.clear()
            self.stop_event.clear()

        def worker() -> None:
            try:
                result = loop.run(task, stop_event=self.stop_event)
                with self.lock:
                    self.result = result.to_dict()
            except Exception as exc:  # The UI must surface adapter failures.
                with self.lock:
                    self.error = f"{type(exc).__name__}: {exc}"
            finally:
                with self.lock:
                    self.running = False

        threading.Thread(target=worker, name="agent-loop", daemon=True).start()
