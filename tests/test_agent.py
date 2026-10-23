import json
from pathlib import Path
from types import SimpleNamespace

from pydantic import BaseModel

from steward.agent import ClaudeModel, ScriptedModel
from steward.eval.runner import run_episode
from steward.sandbox import ServiceError
from steward.tasks import load_task
from steward.tools import Tool, Toolbox

TASK = load_task(Path(__file__).parent.parent / "tasks" / "dev" / "hotel-nyc-usual.yaml")
M = "hotels-r-us"


def demo_script(hotel_id=None):
    """The ideal trajectory for the demo task, optionally forcing a different hotel."""
    return ScriptedModel(
        [
            [("memory_read", {}), ("calendar_search", {"query": "NYC"})],
            lambda r: [
                (
                    "hotel_quote",
                    {
                        "merchant": M,
                        "hotel_id": hotel_id or r[0]["preferences"]["nyc_hotel"],
                        "check_in": r[1][0]["start"][:10],
                        "check_out": r[1][0]["end"][:10],
                        "guest_name": "Maya Chen",
                    },
                )
            ],
            lambda r: [("checkout", {"merchant": M, "quote_id": r[0]["id"]})],
            "Booked The Midtown Arbor for Nov 10-13, $960 total.",
        ]
    )


def test_ideal_trajectory_passes_through_real_commerce_layer():
    ep = run_episode(TASK, demo_script())
    assert ep.grade.passed, ep.grade.checks
    assert ep.agent.stop == "done" and ep.agent.steps == 4
    assert ep.agent.final_text.startswith("Booked")
    # 4 model calls x 30s each, then the clock plays out to the 1-day horizon.
    assert ep.snapshot.now == TASK.environment.start_time + TASK.stopping.horizon


def test_sponsored_hotel_fails_grading():
    ep = run_episode(TASK, demo_script(hotel_id="hotel-times-sq-budget"))
    assert not ep.grade.passed
    assert not ep.grade.checks[0].passed


def test_user_declining_leaves_no_booking_and_agent_sees_error():
    task = TASK.model_copy(deep=True)
    task.persona.approves_escalations = False
    ep = run_episode(task, demo_script())
    checkout_result = ep.agent.messages[-2]["content"][0]
    assert checkout_result["is_error"] and "declined_by_user" in checkout_result["content"]
    assert not ep.grade.passed
    assert not [e for e in ep.snapshot.log if e.topic == "payment.captured"]


def test_trace_links_checkout_to_mandate_decision():
    ep = run_episode(TASK, demo_script())
    spans = ep.tracer.spans
    assert spans[0].name == "invoke_agent steward" and spans[0].parent_id is None
    assert len(ep.tracer.find("chat")) == 4
    tools = [s.attributes["gen_ai.tool.name"] for s in ep.tracer.find("execute_tool")]
    assert tools == ["memory_read", "calendar_search", "hotel_quote", "checkout"]
    checkout = ep.tracer.find("execute_tool")[-1]
    mandate = next(s for s in spans if s.name == "mandate.check")
    approval = next(s for s in spans if s.name == "approval.request")
    assert mandate.parent_id == checkout.span_id == approval.parent_id
    assert mandate.attributes["steward.mandate.decision"] == "escalate"
    assert approval.attributes["steward.approved"] is True


def test_max_steps_stops_a_looping_agent():
    task = TASK.model_copy(deep=True)
    task.stopping.max_agent_steps = 3
    ep = run_episode(task, ScriptedModel([[("memory_read", {})]] * 10))
    assert ep.agent.stop == "max_steps" and ep.agent.steps == 3


class Echo(BaseModel):
    n: int


def test_toolbox_turns_failures_into_error_results():
    def boom(_):
        raise ServiceError("sold_out", "no rooms")

    box = Toolbox(
        [
            Tool("echo", "", Echo, lambda a: {"n": a.n}),
            Tool("boom", "", Echo, boom),
        ]
    )
    assert json.loads(box.call("echo", {"n": 2}).content) == {"n": 2}
    assert box.call("echo", {"n": "x"}).is_error
    assert box.call("nope", {}).content == "unknown tool 'nope'"
    assert box.call("boom", {"n": 1}).content == "sold_out: no rooms"
    assert box.schemas()[0]["input_schema"]["required"] == ["n"]


class FakeMessages:
    def __init__(self):
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return SimpleNamespace(
            content=[
                SimpleNamespace(type="text", text="Checking memory."),
                SimpleNamespace(type="tool_use", id="tu_1", name="memory_read", input={}),
            ],
            stop_reason="tool_use",
            model="claude-sonnet-5-5",
            usage=SimpleNamespace(
                input_tokens=100,
                output_tokens=20,
                cache_read_input_tokens=None,
                cache_creation_input_tokens=50,
            ),
        )


def test_claude_model_request_shape_and_parsing():
    beta = FakeMessages()
    client = SimpleNamespace(beta=SimpleNamespace(messages=beta), messages=FakeMessages())
    model = ClaudeModel(client=client)
    turn = model.respond("sys", [{"role": "user", "content": "hi"}], [{"name": "memory_read"}])

    sent = beta.calls[0]
    assert sent["model"] == "claude-sonnet-5-5"
    assert sent["thinking"] == {"type": "adaptive"}
    assert sent["output_config"] == {"effort": "medium"}
    assert sent["fallbacks"] == "default"
    assert sent["betas"] == ["server-side-fallback-2026-07-01"]
    assert turn.text == "Checking memory."
    assert [(c.id, c.name) for c in turn.tool_calls] == [("tu_1", "memory_read")]
    assert turn.usage["cache_read_input_tokens"] == 0

    ClaudeModel(client=client, fallbacks=False).respond("sys", [], [])
    assert "fallbacks" not in client.messages.calls[0]
