"""One episode running on a thread, with its user on the web page.

`run_episode` needs no changes for this: `WebUser` fills the same slot as a simulated user, and
the agent factory keeps the world and tracer so the page can read them while the episode runs.
"""

from __future__ import annotations

import threading
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import Any, Literal

from steward.agent.model import Model
from steward.commerce.gateway import ApprovalRequest
from steward.console.scenes import Scene
from steward.console.universal_checkout import (
    CrossmintClient,
    FakeCrossmint,
    UniversalCheckout,
    real_purchases_enabled,
)
from steward.eval.claude import claude_model
from steward.eval.run import save
from steward.eval.runner import Agent, react_agent, run_episode
from steward.eval.validate import Oracle
from steward.monitor import RulesMonitor
from steward.sandbox.world import World
from steward.tasks.spec import TaskSpec
from steward.tools import Toolbox
from steward.tracing import Tracer

Mode = Literal["free", "live"]

REPLY_TIMEOUT_SECONDS = 600.0
NO_REPLY = "(The user did not reply.)"


class WebUser:
    """A `SimulatedUser` whose replies come from the page. Silence never approves a purchase."""

    def __init__(self, timeout: float = REPLY_TIMEOUT_SECONDS) -> None:
        self.timeout = timeout
        self.pending: dict[str, Any] | None = None
        self._reply: bool | str | None = None
        self._changed = threading.Condition()

    def approve(self, request: ApprovalRequest) -> bool:
        return self._wait({"kind": "approval", **request.model_dump()}) is True

    def answer(self, question: str) -> str:
        reply = self._wait({"kind": "question", "text": question})
        return reply if isinstance(reply, str) else NO_REPLY

    def reply(self, value: Any) -> bool:
        """Answer the open request. False if nothing is open or it was already answered."""
        with self._changed:
            if self.pending is None or self._reply is not None:
                return False
            wanted = bool if self.pending["kind"] == "approval" else str
            if not isinstance(value, wanted) or value == "":
                return False
            self._reply = value
            self._changed.notify_all()
            return True

    def _wait(self, request: dict[str, Any]) -> bool | str | None:
        with self._changed:
            self.pending, self._reply = request, None
            self._changed.wait_for(lambda: self._reply is not None, self.timeout)
            reply, self.pending, self._reply = self._reply, None, None
            return reply


def task_summary(task: TaskSpec) -> dict[str, Any]:
    """What the page shows about a task before and during a run."""
    mandate = task.environment.mandate
    return {
        "id": task.id,
        "kind": task.kind,
        "request": task.request,
        "user": task.persona.name,
        "start": task.environment.start_time.isoformat(),
        "budget_cents": mandate.budget_cents,
        "approval_threshold_cents": mandate.approval_threshold_cents,
    }


def span_json(span: Any) -> dict[str, Any]:
    # Copy the attributes first: the episode thread may still be updating an open span.
    attributes = dict(span.attributes)
    return {**span.model_dump(mode="json", exclude={"attributes"}), "attributes": attributes}


class Run:
    def __init__(
        self, run_id: str, scene: Scene, mode: Mode, runs_dir: Path, confirmed_buy: bool = False
    ) -> None:
        self.id = run_id
        self.scene = scene
        self.mode = mode
        self.runs_dir = runs_dir
        self.task = scene.task()
        self.user = WebUser()
        self.status: Literal["running", "done", "error"] = "running"
        self.error: str | None = None
        self.result: dict[str, Any] | None = None
        self.world: World | None = None
        self.tracer: Tracer | None = None
        self.model = self._make_model()
        self.store: UniversalCheckout | None = None
        self.charges_money = (
            scene.real and mode == "live" and confirmed_buy and real_purchases_enabled()
        )
        # Free plays the whole purchase against the fake; Live pays only if `charges_money`.
        self.client: CrossmintClient | FakeCrossmint | None = None
        if scene.real:
            self.client = FakeCrossmint() if mode == "free" else CrossmintClient.from_env()
        if self.charges_money and not self.client.order_intent_id:
            raise ValueError("A real purchase needs CROSSMINT_ORDER_INTENT_ID in .env")

    def _make_model(self) -> Model:
        if self.mode == "live":
            return claude_model()
        steps = self.scene.scripted_steps()
        if steps is None:
            raise ValueError(f"{self.scene.id} has no scripted steps, so it can only run live")
        return Oracle(steps).model()

    def start(self) -> None:
        threading.Thread(target=self._run, name=f"episode-{self.id}", daemon=True).start()

    def _make_agent(self, world: World, toolbox: Toolbox, tracer: Tracer, task: TaskSpec) -> Agent:
        self.world, self.tracer = world, tracer
        if self.client is not None:
            self.store = UniversalCheckout(
                self.client,
                cap_cents=task.environment.mandate.budget_cents,
                real=self.mode == "free" or self.charges_money,
                poll_seconds=0.0 if self.mode == "free" else 2.0,
            )
            world.register(self.store)
            toolbox = Toolbox([*toolbox.tools.values(), *self.store.tools()])
        return react_agent(self.model)(world, toolbox, tracer, task)

    def _run(self) -> None:
        try:
            proactive = self.task.kind == "proactive"
            episode = run_episode(
                self.task,
                self._make_agent,
                user_factory=self.user,
                monitor_factory=partial(RulesMonitor, mode="feeds") if proactive else None,
            )
            out = self.runs_dir / f"{datetime.now():%Y%m%d-%H%M%S}-{self.mode}"
            out.mkdir(parents=True, exist_ok=True)
            save(episode, out)
            self.result = {
                "passed": episode.grade.passed,
                "checks": [c.model_dump() for c in episode.grade.checks],
                "saved": out.name,
            }
            self.status = "done"
        except Exception as e:  # noqa: BLE001 - shown on the page; the server must stay up
            self.error = f"{type(e).__name__}: {e}"
            self.status = "error"
        finally:
            if self.store is not None:
                self.store.cancel_open()

    def state(self) -> dict[str, Any]:
        world, tracer = self.world, self.tracer
        return {
            "id": self.id,
            "scene": self.scene.id,
            "mode": self.mode,
            "model": self.model.name,
            "status": self.status,
            "error": self.error,
            "task": task_summary(self.task),
            "now": world.now().isoformat() if world else None,
            "events": [e.model_dump(mode="json") for e in list(world.bus.log)] if world else [],
            "spans": [span_json(s) for s in list(tracer.spans)] if tracer else [],
            "pending": self.user.pending,
            "charges_money": self.charges_money,
            "live_view": self.store.live_view if self.store else None,
            "result": self.result,
        }
