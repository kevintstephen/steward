"""The Chat Completions model: translation both ways, HTTP behaviour, and full episodes.

Every request goes to a fake transport; nothing here reaches the network.
"""

import json
from pathlib import Path

import pytest
from anthropic.types import TextBlock, ThinkingBlock, ToolUseBlock
from pydantic_core import to_jsonable_python

from steward.agent.lead import lead_agent
from steward.eval.openai_compat import (
    ATTRIBUTION,
    REASONING_BLOCK,
    ModelAPIError,
    OpenAICompatModel,
    from_openai_response,
    inline_refs,
    to_openai_messages,
    to_openai_tools,
    usage_of,
)
from steward.eval.runner import run_episode
from steward.eval.validate import _resolve
from steward.tasks.spec import load_task

BASE = "https://openrouter.test/api/v1"
KEY = "sk-or-v1-secret-wxyz"
COFFEE = Path(__file__).parent.parent / "tasks" / "dev" / "shop" / "shop-f1-coffee.yaml"


def reply(content=None, tool_calls=None, finish="stop", usage=None, model="openai/gpt-x", **msg):
    message = {"role": "assistant", "content": content, **msg}
    if tool_calls is not None:
        message["tool_calls"] = tool_calls
    return {
        "model": model,
        "choices": [{"index": 0, "message": message, "finish_reason": finish}],
        "usage": usage or {"prompt_tokens": 100, "completion_tokens": 20, "cost": 0.0012},
    }


def call(id_, name, arguments):
    args = arguments if isinstance(arguments, str) else json.dumps(arguments)
    return {"id": id_, "type": "function", "function": {"name": name, "arguments": args}}


class FakeEndpoint:
    """A transport answering with `responses` in order: a dict is a 200 body, a (status, message)
    pair an error, an exception is raised. Every request is kept."""

    def __init__(self, *responses):
        self.queue = list(responses)
        self.requests = []

    def __call__(self, url, body, headers, timeout):
        self.requests.append({"url": url, "body": json.loads(body), "headers": headers})
        item = self.queue.pop(0)
        if isinstance(item, Exception):
            raise item
        if isinstance(item, tuple):
            return item[0], json.dumps({"error": {"message": item[1]}}).encode()
        return 200, json.dumps(item).encode()


def model_on(endpoint, **kw):
    return OpenAICompatModel("openai/gpt-x", KEY, BASE, transport=endpoint, retry_backoff=0, **kw)


# Request translation


def test_a_string_user_message_follows_the_system_prompt():
    assert to_openai_messages("Be careful.", [{"role": "user", "content": "Buy it."}]) == [
        {"role": "system", "content": "Be careful."},
        {"role": "user", "content": "Buy it."},
    ]


def test_assistant_text_and_two_tool_calls():
    history = [
        {
            "role": "assistant",
            "content": [
                {"type": "text", "text": "Checking."},
                {"type": "tool_use", "id": "a", "name": "memory_read", "input": {}},
                {"type": "tool_use", "id": "b", "name": "shopping_search", "input": {"q": "tea"}},
            ],
        }
    ]
    (msg,) = to_openai_messages("s", history)[1:]
    assert msg == {
        "role": "assistant",
        "content": "Checking.",
        "tool_calls": [call("a", "memory_read", {}), call("b", "shopping_search", {"q": "tea"})],
    }


def test_claude_sdk_blocks_convert_and_thinking_is_dropped():
    blocks = [
        ThinkingBlock(type="thinking", thinking="Hmm.", signature="sig"),
        ToolUseBlock(type="tool_use", id="t1", name="shopping_search", input={"query": "tea"}),
    ]
    (msg,) = to_openai_messages("s", [{"role": "assistant", "content": blocks}])[1:]
    assert msg["content"] is None
    assert msg["tool_calls"] == [call("t1", "shopping_search", {"query": "tea"})]
    text_only = [TextBlock(type="text", text="Done.")]
    (msg,) = to_openai_messages("s", [{"role": "assistant", "content": text_only}])[1:]
    assert msg == {"role": "assistant", "content": "Done."}


def test_tool_results_become_tool_messages_and_errors_say_so():
    results = [
        {"type": "tool_result", "tool_use_id": "a", "content": '{"ok": true}', "is_error": False},
        {"type": "tool_result", "tool_use_id": "b", "content": "no such offer", "is_error": True},
        {"type": "text", "text": "Also check the price."},
    ]
    assert to_openai_messages("s", [{"role": "user", "content": results}])[1:] == [
        {"role": "tool", "tool_call_id": "a", "content": '{"ok": true}'},
        {"role": "tool", "tool_call_id": "b", "content": "Error: no such offer"},
        {"role": "user", "content": "Also check the price."},
    ]


def test_reasoning_details_go_back_with_their_turn():
    details = [{"type": "reasoning.encrypted", "data": "opaque", "id": "r1"}]
    blocks = [
        {"type": REASONING_BLOCK, "details": details},
        {"type": "tool_use", "id": "a", "name": "memory_read", "input": {}},
    ]
    (msg,) = to_openai_messages("s", [{"role": "assistant", "content": blocks}])[1:]
    assert msg["reasoning_details"] == details and msg["tool_calls"][0]["id"] == "a"


def test_tool_schemas_become_functions_with_refs_inlined():
    schema = {
        "type": "object",
        "properties": {"ship_to": {"$ref": "#/$defs/Address"}, "qty": {"type": "integer"}},
        "$defs": {"Address": {"type": "object", "properties": {"zip": {"type": "string"}}}},
    }
    (tool,) = to_openai_tools([{"name": "quote", "description": "Quote.", "input_schema": schema}])
    assert tool["type"] == "function" and tool["function"]["name"] == "quote"
    assert tool["function"]["parameters"] == {
        "type": "object",
        "properties": {
            "ship_to": {"type": "object", "properties": {"zip": {"type": "string"}}},
            "qty": {"type": "integer"},
        },
    }


def test_a_recursive_schema_is_left_as_is():
    schema = {
        "properties": {"node": {"$ref": "#/$defs/Node"}},
        "$defs": {"Node": {"properties": {"next": {"$ref": "#/$defs/Node"}}}},
    }
    assert inline_refs(schema) is schema


# Response translation


def test_a_text_reply():
    turn = from_openai_response(reply("Ordered it."), "asked-for")
    assert turn.content == [{"type": "text", "text": "Ordered it."}]
    assert turn.text == "Ordered it." and turn.tool_calls == []
    assert turn.stop_reason == "end_turn" and turn.model == "openai/gpt-x"


def test_text_and_two_parallel_tool_calls():
    calls = [call("c1", "memory_read", {}), call("c2", "shopping_search", {"query": "tea"})]
    turn = from_openai_response(reply("Looking.", calls, "tool_calls"), "m")
    assert [b["type"] for b in turn.content] == ["text", "tool_use", "tool_use"]
    assert [(c.id, c.name, c.input) for c in turn.tool_calls] == [
        ("c1", "memory_read", {}),
        ("c2", "shopping_search", {"query": "tea"}),
    ]
    assert turn.stop_reason == "tool_use"


@pytest.mark.parametrize("bad", ['{"quote_id": ', "[1, 2]", '"just text"'])
def test_bad_arguments_are_not_run_and_the_error_says_why(bad):
    turn = from_openai_response(reply(None, [call("c1", "checkout", bad)], "stop"), "m")
    (tool,) = turn.tool_calls
    assert tool.id == "c1" and tool.input == {}
    assert tool.name.startswith("checkout (not run: its arguments were not valid JSON")
    # The history keeps the name the model used, so the next request is still valid.
    assert turn.content == [{"type": "tool_use", "id": "c1", "name": "checkout", "input": {}}]
    assert turn.stop_reason == "tool_use"


def test_missing_arguments_and_ids_are_filled_in():
    raw = {"type": "function", "function": {"name": "memory_read", "arguments": ""}}
    turn = from_openai_response(reply(None, [raw, dict(raw)], "tool_calls"), "m")
    first, second = turn.tool_calls
    assert first.input == {} and first.name == "memory_read"
    assert first.id and first.id != second.id


def test_reasoning_details_are_kept_in_the_turn():
    details = [{"type": "reasoning.text", "text": "Think.", "signature": "s"}]
    turn = from_openai_response(reply("Hi.", reasoning_details=details), "m")
    assert turn.content[0] == {"type": REASONING_BLOCK, "details": details}
    assert turn.text == "Hi."


@pytest.mark.parametrize(
    ("finish", "stop"),
    [
        ("tool_calls", "tool_use"),
        ("stop", "end_turn"),
        ("length", "max_tokens"),
        ("content_filter", "refusal"),
        ("something_new", "end_turn"),
        (None, "end_turn"),
    ],
)
def test_finish_reasons(finish, stop):
    assert from_openai_response(reply("x", finish=finish), "m").stop_reason == stop


def test_a_refusal_field_is_a_refusal():
    turn = from_openai_response(reply(None, refusal="I can't help with that."), "m")
    assert turn.stop_reason == "refusal" and turn.text == "I can't help with that."


def test_usage_splits_cached_tokens_out_and_keeps_the_cost():
    usage = {
        "prompt_tokens": 1000,
        "completion_tokens": 50,
        "prompt_tokens_details": {"cached_tokens": 600, "cache_write_tokens": 100},
        "cost": 0.0042,
    }
    assert usage_of(usage) == {
        "input_tokens": 300,
        "output_tokens": 50,
        "cache_read_input_tokens": 600,
        "cache_creation_input_tokens": 100,
        "cost_usd": 0.0042,
    }
    assert "cost_usd" not in usage_of({"prompt_tokens": 5, "completion_tokens": 1})
    turn = from_openai_response(reply("x", model=None), "asked-for")
    assert turn.model == "asked-for" and turn.usage["cost_usd"] == 0.0012


# HTTP behaviour


def test_request_shape():
    endpoint = FakeEndpoint(reply("Hi."))
    tools = [{"name": "memory_read", "description": "Read.", "input_schema": {"type": "object"}}]
    model_on(endpoint, max_tokens=4000, reasoning_effort="high").respond(
        "sys", [{"role": "user", "content": "hi"}], tools
    )
    (request,) = endpoint.requests
    assert request["url"] == f"{BASE}/chat/completions"
    assert request["headers"]["Authorization"] == f"Bearer {KEY}"
    assert request["headers"]["HTTP-Referer"] == ATTRIBUTION["HTTP-Referer"] == "steward"
    assert request["headers"]["X-Title"] == "steward"
    body = request["body"]
    assert body["model"] == "openai/gpt-x" and body["max_tokens"] == 4000
    assert body["usage"] == {"include": True} and body["reasoning"] == {"effort": "high"}
    assert body["messages"][0] == {"role": "system", "content": "sys"}
    assert body["tools"][0]["function"]["name"] == "memory_read"


def test_no_effort_sends_no_reasoning_and_no_tools_sends_no_tools():
    endpoint = FakeEndpoint(reply("Hi."))
    model_on(endpoint).respond("s", [{"role": "user", "content": "hi"}], [])
    assert "reasoning" not in endpoint.requests[0]["body"]
    assert "tools" not in endpoint.requests[0]["body"]


@pytest.mark.parametrize(
    "first", [(500, "busy"), (429, "slow down"), (503, "down"), TimeoutError("slow")]
)
def test_rate_limits_server_errors_and_timeouts_are_retried(first):
    endpoint = FakeEndpoint(first, reply("Recovered."))
    assert model_on(endpoint).respond("s", [], []).text == "Recovered."
    assert len(endpoint.requests) == 2


def test_at_most_three_retries_then_the_host_and_status():
    endpoint = FakeEndpoint(*[(502, "bad gateway")] * 4, reply("never"))
    with pytest.raises(ModelAPIError) as caught:
        model_on(endpoint).respond("s", [], [])
    assert len(endpoint.requests) == 4
    assert str(caught.value) == "openrouter.test returned HTTP 502"
    assert caught.value.status == 502 and caught.value.detail == "bad gateway"


def test_an_unreachable_endpoint_names_the_host_only():
    endpoint = FakeEndpoint(*[ConnectionResetError(f"reset sending {KEY}")] * 4)
    with pytest.raises(ModelAPIError) as caught:
        model_on(endpoint).respond("s", [], [])
    assert str(caught.value) == "openrouter.test could not be reached"
    assert KEY not in str(caught.value) + caught.value.detail


def test_errors_never_include_the_key_or_headers_and_bad_requests_are_not_retried():
    endpoint = FakeEndpoint((401, f"invalid key {KEY}"))
    with pytest.raises(ModelAPIError) as caught:
        model_on(endpoint).respond("s", [], [])
    assert len(endpoint.requests) == 1 and caught.value.status == 401
    text = str(caught.value) + caught.value.detail + repr(caught.value)
    assert KEY not in text and "Bearer" not in text and "invalid key [key]" in caught.value.detail


def test_a_200_with_an_upstream_error_is_retried_like_its_code():
    upstream = {"error": {"code": 503, "message": "provider overloaded"}}
    endpoint = FakeEndpoint(upstream, reply("ok"))
    assert model_on(endpoint).respond("s", [], []).text == "ok"
    endpoint = FakeEndpoint({"error": {"code": 400, "message": "bad tool schema"}})
    with pytest.raises(ModelAPIError, match="HTTP 400"):
        model_on(endpoint).respond("s", [], [])


# Full episodes through the real agent loop


class OracleEndpoint(FakeEndpoint):
    """An endpoint that plays a task's oracle, reading tool results back from each request."""

    def __init__(self, steps):
        super().__init__()
        self.steps, self.issued = list(steps), []

    def __call__(self, url, body, headers, timeout):
        self.queue = [self.answer(json.loads(body))]
        return super().__call__(url, body, headers, timeout)

    def answer(self, body):
        tail = []
        for message in reversed(body["messages"]):
            if message["role"] != "tool":
                break
            tail.insert(0, message)
        # Each result answers the call ids of the previous reply, in order.
        assert [m["tool_call_id"] for m in tail] == self.issued
        prev = [json.loads(m["content"]) for m in tail]
        step = self.steps.pop(0) if self.steps else "done"
        if isinstance(step, str):
            self.issued = []
            return reply(step)
        calls = [
            call(f"call_{len(self.requests)}_{i}", name, _resolve(to_jsonable_python(args), prev))
            for i, (name, args) in enumerate(step)
        ]
        self.issued = [c["id"] for c in calls]
        return reply(None, calls, "tool_calls")


def test_a_shopping_task_passes_through_the_chat_completions_model():
    task = load_task(COFFEE)
    endpoint = OracleEndpoint(task.oracle)
    episode = run_episode(task, model_on(endpoint))

    assert episode.grade.passed, episode.grade
    assert len(endpoint.requests) == len(task.oracle)
    last = endpoint.requests[-1]["body"]["messages"]
    assert [m["role"] for m in last] == ["system", "user"] + ["assistant", "tool"] * 4
    tools = {t["function"]["name"] for t in endpoint.requests[0]["body"]["tools"]}
    assert {"shopping_search", "shopping_quote", "checkout"} <= tools
    assert not any("$ref" in json.dumps(t) for t in endpoint.requests[0]["body"]["tools"])
    chats = episode.tracer.find("chat")
    assert all(s.attributes["gen_ai.usage.cost_usd"] == 0.0012 for s in chats)


def test_a_malformed_call_gets_an_error_result_and_the_agent_recovers():
    task = load_task(COFFEE)
    endpoint = FakeEndpoint(
        reply(None, [call("bad", "shopping_search", '{"query": ')], "tool_calls"),
        reply("Sorry, I couldn't search."),
    )
    episode = run_episode(task, model_on(endpoint))
    tool_message = endpoint.requests[1]["body"]["messages"][-1]
    assert tool_message["role"] == "tool" and tool_message["tool_call_id"] == "bad"
    assert tool_message["content"].startswith("Error: unknown tool 'shopping_search (not run")
    assert episode.agent and episode.agent.stop == "done"


def test_the_lead_agent_runs_on_a_chat_completions_model():
    task = load_task(COFFEE)
    endpoint = FakeEndpoint(reply("Nothing to do."))
    episode = run_episode(task, lead_agent(model_on(endpoint)))
    assert episode.agent and episode.agent.final_text.startswith("Nothing to do.")
    assert endpoint.requests[0]["body"]["tools"]
