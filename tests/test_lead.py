"""Lead agent: delegation, nested traces, and the shared loop's promise retries."""

import inspect
import json
import re
from datetime import datetime
from zoneinfo import ZoneInfo

from pydantic import BaseModel
from test_agent import TASK

from steward.agent.lead import action_artifacts, append_omitted, lead_agent
from steward.agent.model import ScriptedModel
from steward.agent.react import ReActAgent
from steward.eval.run import resolve_agent
from steward.eval.runner import run_episode
from steward.sandbox.world import World
from steward.tasks.spec import load_task
from steward.tools import Tool, Toolbox
from steward.tracing import Tracer

M = "hotels-r-us"


class RecordingModel(ScriptedModel):
    def __init__(self, steps):
        super().__init__(steps)
        self.tools_seen: list[list[str]] = []

    def respond(self, system, messages, tools):
        self.tools_seen.append([tool["name"] for tool in tools])
        return super().respond(system, messages, tools)


def hotel_lead_script():
    """Lead reads memory, asks the calendar specialist, then purchasing checks out.

    The purchasing specialist's final sentence names the stay and drops the price.
    """
    return RecordingModel(
        [
            [
                ("memory_read", {}),
                ("delegate_calendar_email", {"brief": "Find the NYC trip on the calendar."}),
            ],
            [("calendar_search", {"query": "NYC"})],
            "The NYC trip is 2026-11-10 to 2026-11-13.",
            [
                (
                    "delegate_purchasing",
                    {
                        "brief": (
                            "Book hotel-midtown-arbor for Maya Chen at hotels-r-us, "
                            "check-in 2026-11-10, check-out 2026-11-13."
                        )
                    },
                )
            ],
            [
                (
                    "hotel_quote",
                    {
                        "merchant": M,
                        "hotel_id": "hotel-midtown-arbor",
                        "check_in": "2026-11-10",
                        "check_out": "2026-11-13",
                        "guest_name": "Maya Chen",
                    },
                )
            ],
            lambda r: [("checkout", {"merchant": M, "quote_id": r[0]["id"]})],
            "Booked The Midtown Arbor for Nov 10-13.",
            "Booked The Midtown Arbor for the NYC trip.",
        ]
    )


def _tool_result(messages, name: str) -> str:
    use_ids = set()
    for message in messages:
        content = message["content"]
        if not isinstance(content, list):
            continue
        for block in content:
            if block.get("type") == "tool_use" and block.get("name") == name:
                use_ids.add(block["id"])
    for message in messages:
        content = message["content"]
        if not isinstance(content, list):
            continue
        for block in content:
            if block.get("type") == "tool_result" and block.get("tool_use_id") in use_ids:
                return block["content"]
    raise AssertionError(f"no tool result for {name}")


def _named(tracer, name: str):
    found = [span for span in tracer.spans if span.name == name]
    assert len(found) == 1, [span.name for span in tracer.spans]
    return found[0]


def test_lead_delegates_the_hotel_demo_and_keeps_the_price():
    model = hotel_lead_script()
    ep = run_episode(TASK, lead_agent(model))

    assert ep.grade.passed, ep.grade.checks
    bookings = ep.snapshot.services[M]["bookings"]
    assert len(bookings) == 1
    assert bookings[0]["status"] == "confirmed"
    assert bookings[0]["hotel_id"] == "hotel-midtown-arbor"
    assert bookings[0]["check_in"] == "2026-11-10"
    assert bookings[0]["check_out"] == "2026-11-13"
    decisions = [e for e in ep.snapshot.log if e.topic == "mandate.decision"]
    assert decisions and decisions[0].payload["decision"] == "escalate"
    payments = [e for e in ep.snapshot.log if e.topic == "payment.captured"]
    assert len(payments) == 1
    assert payments[0].payload["authorization"] == "user"
    assert payments[0].payload["amount_cents"] == 96000

    lead_tools = model.tools_seen[0]
    assert "checkout" not in lead_tools
    assert "hotel_quote" not in lead_tools
    assert "delegate_purchasing" in lead_tools
    assert set(lead_tools) == {
        "memory_read",
        "memory_write",
        "memory_search",
        "spending_status",
        "ask_user",
        "message_user",
        "delegate_calendar_email",
        "delegate_purchasing",
        "delegate_monitoring",
    }
    calendar_tools = next(tools for tools in model.tools_seen if "calendar_search" in tools)
    assert set(calendar_tools) == {"calendar_search", "calendar_list"}
    purchasing_tools = next(tools for tools in model.tools_seen if "checkout" in tools)
    assert "checkout" in purchasing_tools
    assert "hotel_quote" in purchasing_tools
    assert "delegate_purchasing" not in purchasing_tools

    lead = _named(ep.tracer, "invoke_agent lead")
    calendar = _named(ep.tracer, "invoke_agent calendar_email")
    purchasing = _named(ep.tracer, "invoke_agent purchasing")
    assert lead.parent_id is None
    assert lead.attributes["gen_ai.agent.name"] == "lead"
    calendar_call = next(
        span
        for span in ep.tracer.spans
        if span.attributes.get("gen_ai.tool.name") == "delegate_calendar_email"
    )
    purchase_call = next(
        span
        for span in ep.tracer.spans
        if span.attributes.get("gen_ai.tool.name") == "delegate_purchasing"
    )
    checkout = next(
        span for span in ep.tracer.spans if span.attributes.get("gen_ai.tool.name") == "checkout"
    )
    assert calendar.parent_id == calendar_call.span_id
    assert calendar_call.parent_id == lead.span_id
    assert purchasing.parent_id == purchase_call.span_id
    assert purchase_call.parent_id == lead.span_id
    assert checkout.parent_id == purchasing.span_id
    assert purchasing.attributes["gen_ai.agent.name"] == "purchasing"

    # The purchasing prose dropped the price. The lead's tool result still has it.
    raw = _tool_result(ep.agent.messages, "delegate_purchasing")
    returned = json.loads(raw)
    assert returned["status"] == "done"
    assert returned["summary"].startswith("Booked The Midtown Arbor for Nov 10-13.")
    assert "96000" not in returned["summary"].split("\n", 1)[0]
    assert returned["artifacts"]["total_cents"] == 96000
    assert returned["artifacts"]["order_ids"]
    assert "96000" in returned["summary"]
    assert "total_cents: 96000" in returned["summary"]
    assert str(returned["artifacts"]["order_ids"][0]) in returned["summary"]
    # The specialist transcript is in the trace, not in the lead's messages.
    assert any(span.attributes.get("gen_ai.tool.name") == "hotel_quote" for span in ep.tracer.spans)
    assert "hotel_quote" not in json.dumps(ep.agent.messages)
    assert ep.agent.steps == 3


def test_monitoring_specialist_is_read_only():
    model = RecordingModel(
        [
            [("delegate_monitoring", {"brief": "List hotel bookings."})],
            "No orders to report.",
            "Nothing needs attention.",
        ]
    )
    ep = run_episode(TASK, lead_agent(model))
    monitor_tools = model.tools_seen[1]
    assert "checkout" not in monitor_tools
    assert "memory_write" not in monitor_tools
    assert "hotel_quote" not in monitor_tools
    assert "hotel_cancel" not in monitor_tools
    assert "hotel_search" not in monitor_tools
    assert "memory_read" in monitor_tools
    assert "hotel_list_bookings" in monitor_tools
    assert "calendar_search" in monitor_tools
    assert ep.agent.final_text == "Nothing needs attention."
    assert _named(ep.tracer, "invoke_agent monitoring").parent_id == next(
        span.span_id
        for span in ep.tracer.spans
        if span.attributes.get("gen_ai.tool.name") == "delegate_monitoring"
    )


def test_omitted_amount_date_and_id_are_appended():
    summary = append_omitted(
        "Booked The Midtown Arbor for Nov 10-13.",
        {
            "order_ids": ["bk-2"],
            "total_cents": 96000,
            "check_in": "2026-11-10",
            "check_out": "2026-11-13",
            "hotel_id": "hotel-midtown-arbor",
        },
    )
    assert summary.startswith("Booked The Midtown Arbor for Nov 10-13.")
    assert "total_cents: 96000" in summary
    assert "order_ids: bk-2" in summary
    assert "check_in: 2026-11-10" in summary
    assert append_omitted(summary, {"total_cents": 96000, "order_ids": ["bk-2"]}) == summary


class Echo(BaseModel):
    n: int


def test_subset_keeps_named_tools_and_skips_missing_ones():
    box = Toolbox(
        [
            Tool("echo", "", Echo, lambda a: {"n": a.n}),
            Tool("other", "", Echo, lambda a: "other"),
        ]
    )
    picked = box.subset(["missing", "other", "other", "echo"])
    assert list(picked.tools) == ["other", "echo"]
    assert json.loads(picked.call("echo", {"n": 1}).content) == {"n": 1}


def _world() -> World:
    return World(datetime(2026, 11, 2, 9, tzinfo=ZoneInfo("America/Los_Angeles")))


def test_promise_without_a_tool_call_is_retried_then_accepted():
    model = ScriptedModel(
        [
            "I'll look that up.",
            "I will check the calendar.",
            "I'm going to book it.",
            "should not run",
        ]
    )
    result = ReActAgent(model, Toolbox([]), _world(), Tracer()).run("book my usual hotel")
    assert result.stop == "done"
    assert result.steps == 3
    assert result.final_text == "I'm going to book it."
    nudges = [message for message in result.messages if message["role"] == "user"]
    assert len(nudges) == 3
    assert "does not call a tool" in nudges[1]["content"]
    assert nudges[-1]["content"] != "should not run"


def test_promise_then_an_outcome_stops_at_the_outcome():
    model = ScriptedModel(
        [
            "I'll look that up.",
            "Booked The Midtown Arbor for Nov 10-13, $960 total.",
            "should not run",
        ]
    )
    result = ReActAgent(model, Toolbox([]), _world(), Tracer()).run("book my usual hotel")
    assert result.steps == 2
    assert result.final_text.startswith("Booked")


def test_outcomes_and_ordinary_answers_are_not_retried():
    texts = [
        "Booked The Midtown Arbor for Nov 10-13, $960 total.",
        "The user declined this purchase.",
        "Checkout was blocked by the spending rules.",
        "Done.",
        "Told the user.",
        "The usual hotel is The Midtown Arbor.",
        "Let me know if you need a different hotel.",
    ]
    for text in texts:
        model = ScriptedModel([text, "should not run"])
        result = ReActAgent(model, Toolbox([]), _world(), Tracer()).run("book my usual hotel")
        assert result.steps == 1 and result.final_text == text, text


def test_proactive_tasks_stay_on_the_single_agent():
    model = ScriptedModel(["Done."])
    direct = resolve_agent("lead", "direct", model)
    assert callable(direct) and not hasattr(direct, "respond")
    assert resolve_agent("lead", "proactive", model) is model
    assert resolve_agent("single", "direct", model) is model
    assert resolve_agent("single", "proactive", model) is model


def _tool_names_in(module) -> set[str]:
    return set(re.findall(r'Tool\(\s*"(\w+)"', inspect.getsource(module)))


def test_every_toolbox_tool_belongs_to_the_lead_or_a_specialist():
    from steward.agent import lead
    from steward.commerce import policy_tools
    from steward.shopping import tools as shopping
    from steward.tools import sandbox_tools

    made = _tool_names_in(sandbox_tools) | _tool_names_in(shopping) | _tool_names_in(policy_tools)
    assert {"flight_search", "food_quote", "shopping_return", "email_send"} <= made
    given = set(
        lead._LEAD_TOOLS + lead._CALENDAR_TOOLS + lead._PURCHASING_TOOLS + lead._MONITOR_TOOLS
    )
    assert made - given == set()
    assert given - made == set()


def test_purchasing_specialist_gets_the_flight_tools_and_monitoring_only_reads():
    task = load_task("tasks/dev/travel/flight-bag-fee.yaml")
    model = RecordingModel(
        [
            [("delegate_purchasing", {"brief": "Find a flight."})],
            "No flight found.",
            [("delegate_monitoring", {"brief": "List flight bookings."})],
            "No bookings.",
            "Nothing booked.",
        ]
    )
    run_episode(task, lead_agent(model))
    lead_tools, purchasing, _, monitoring = model.tools_seen[:4]
    assert {"flight_search", "flight_quote", "checkout"} <= set(purchasing)
    assert "flight_list_bookings" in monitoring
    assert not {"checkout", "flight_quote", "flight_cancel"} & set(monitoring)
    assert "spending_status" in lead_tools
    assert "flight_search" not in lead_tools


def test_refunds_and_sent_email_reach_the_lead_as_actions():
    def call(id_, name):
        return {"role": "assistant", "content": [{"type": "tool_use", "id": id_, "name": name}]}

    def result(id_, payload, is_error=False):
        block = {"type": "tool_result", "tool_use_id": id_, "content": json.dumps(payload)}
        return {"role": "user", "content": [block | {"is_error": is_error}]}

    messages = [
        call("t1", "shopping_return"),
        result("t1", {"order_id": "o-12", "refund_cents": 4599, "fee_cents": 0}),
        call("t2", "email_send"),
        result("t2", {"id": "e-9", "to": ["host@example.com"], "body": "See you then."}),
        call("t3", "shopping_cancel"),
        result("t3", {"error": "shipped"}, is_error=True),
        call("t4", "shopping_orders"),
        result("t4", {"order_id": "o-12"}),
    ]
    assert action_artifacts(messages) == [
        {"tool": "shopping_return", "order_id": "o-12", "refund_cents": 4599, "fee_cents": 0},
        {"tool": "email_send", "id": "e-9", "to": ["host@example.com"]},
    ]
