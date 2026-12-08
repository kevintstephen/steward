"""Minimal span tracer using OpenTelemetry GenAI attribute names.

Spans are kept in memory and written as JSON lines; nothing here depends on the OpenTelemetry
SDK, but attribute names follow the GenAI semantic conventions (gen_ai.operation.name,
gen_ai.request.model, gen_ai.tool.name, ...) so traces can be exported to OTel later.
Steward-specific attributes use the `steward.` prefix.

Each span records both simulated time (what the agent experienced) and wall time. Every span's
start and end also go to the process-wide sinks in `steward.tracing.sinks` (none by default).
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field
from pydantic_core import to_jsonable_python

from steward.tracing import sinks


class Span(BaseModel):
    span_id: int
    parent_id: int | None
    name: str
    sim_start: datetime | None = None
    sim_end: datetime | None = None
    wall_ms: float = 0.0
    status: str = "ok"
    attributes: dict[str, Any] = Field(default_factory=dict)

    def update(self, attributes: dict[str, Any]) -> None:
        self.attributes.update(to_jsonable_python(attributes))


class Tracer:
    def __init__(self, clock: Callable[[], datetime] | None = None) -> None:
        self.spans: list[Span] = []
        self._stack: list[Span] = []
        self._clock = clock
        sinks.autoload()

    @property
    def clock(self) -> Callable[[], datetime] | None:
        return self._clock

    @contextmanager
    def span(self, name: str, attributes: dict[str, Any] | None = None) -> Iterator[Span]:
        s = Span(
            span_id=len(self.spans) + 1,
            parent_id=self._stack[-1].span_id if self._stack else None,
            name=name,
            sim_start=self._clock() if self._clock else None,
        )
        s.update(attributes or {})
        self.spans.append(s)
        self._stack.append(s)
        sinks.started(self, s)
        t0 = time.perf_counter()
        try:
            yield s
        except Exception as e:
            s.status = "error"
            s.update({"error.type": type(e).__name__, "error.message": str(e)})
            raise
        finally:
            s.wall_ms = round((time.perf_counter() - t0) * 1000, 3)
            s.sim_end = self._clock() if self._clock else None
            self._stack.pop()
            sinks.ended(self, s)

    def find(self, operation: str) -> list[Span]:
        return [s for s in self.spans if s.attributes.get("gen_ai.operation.name") == operation]

    def write_jsonl(self, path: str | Path) -> None:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.writelines(json.dumps(s.model_dump(mode="json")) + "\n" for s in self.spans)
