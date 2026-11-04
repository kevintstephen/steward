import sys
import types
from functools import partial
from pathlib import Path

import pytest

from steward.agent.model import ScriptedModel
from steward.eval.run import IMESSAGE_MODULE, resolve_user
from steward.eval.runner import run_episode
from steward.eval.validate import Oracle
from steward.monitor import RulesMonitor
from steward.sandbox.user import DEFAULT_ANSWER, LLMUser, ScriptedUser
from steward.tasks.spec import load_task

WRONG_ADDRESS = load_task(
    Path(__file__).parent.parent / "tasks" / "dev" / "proactive" / "wrong-address.yaml"
)


def replies(user_factory):
    ep = run_episode(
        WRONG_ADDRESS,
        Oracle(WRONG_ADDRESS.oracle).model(),
        user_factory=user_factory,
        monitor_factory=partial(RulesMonitor),
    )
    assert ep.grade.passed
    return [e.payload["text"] for e in ep.snapshot.log if e.topic == "message.from_user"]


def test_the_scripted_user_gives_the_fixed_answer():
    assert replies(resolve_user("scripted", ScriptedModel([]), "Yes, send it there.")) == [
        "Yes, send it there."
    ]
    assert replies(resolve_user("scripted", ScriptedModel([]))) == [DEFAULT_ANSWER]


def test_the_llm_user_plays_the_persona_through_the_model():
    user = resolve_user("llm", ScriptedModel(["Yes please."]))(WRONG_ADDRESS)
    assert isinstance(user, LLMUser) and user.persona == WRONG_ADDRESS.persona


def test_imessage_needs_lane_ks_module(monkeypatch):
    monkeypatch.setitem(sys.modules, IMESSAGE_MODULE, None)  # not importable
    with pytest.raises(ValueError, match=r"needs `user_factory\(task\)` in steward.live.imessage"):
        resolve_user("imessage", ScriptedModel([]))
    module = types.ModuleType(IMESSAGE_MODULE)
    module.user_factory = lambda task: ScriptedUser(task.persona, default_answer="Sure.")
    monkeypatch.setitem(sys.modules, IMESSAGE_MODULE, module)
    assert replies(resolve_user("imessage", ScriptedModel([]))) == ["Sure."]
