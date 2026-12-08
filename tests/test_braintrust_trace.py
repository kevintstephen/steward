"""Chat turns traced to Braintrust: spans per turn, opt-in only, failures stay silent, redaction.

Every upload goes to a fake Braintrust logger; nothing here reaches the network.
"""

from __future__ import annotations

import json
import logging
import sys
import time
import types
from datetime import datetime, timedelta, timezone

import pytest

from steward.commerce.rules_book import RulesBook
from steward.commerce.store import MemoryStore
from steward.console.chat import ChatSession
from steward.eval import braintrust_trace as bt
from steward.eval.validate import Oracle
from steward.tracing import Tracer, sinks

PT = timezone(timedelta(hours=-8))
NOW = datetime(2026, 11, 29, 9, tzinfo=PT)
HOME = {"line1": "450 Serra Mall", "city": "Stanford", "state": "CA", "zip": "94305"}
QUOTE = [
    "apparel_quote",
    {"merchant": "uniqlo", "sku": "uld-jacket", "size": "M", "color": "Black", "ship_to": HOME},
]
SECRET = "sk-or-v1-" + "a1b2c3d4" * 6


class FakeSpan:
    def __init__(self, log, name, type, start_time, parent=None, **event):
        self.log, self.name, self.type, self.event = log, name, type, event
        self.start_time, self.end_time, self.parent, self.children = start_time, None, parent, []
        log.append(self)

    def start_span(self, name=None, type=None, start_time=None, set_current=None, **event):
        assert set_current is False
        child = FakeSpan(self.log, name, type, start_time, parent=self, **event)
        self.children.append(child)
        return child

    def end(self, end_time=None):
        self.end_time = end_time
        return end_time


class FakeLogger:
    def __init__(self):
        self.spans, self.flushes = [], 0

    def start_span(self, name=None, type=None, start_time=None, set_current=None, **event):
        assert set_current is False
        return FakeSpan(self.spans, name, type, start_time, **event)

    def flush(self):
        self.flushes += 1

    @property
    def roots(self):
        return [s for s in self.spans if s.parent is None]


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    monkeypatch.delenv(sinks.BRAINTRUST_VAR, raising=False)
    monkeypatch.delenv(bt.KEY_VAR, raising=False)
    monkeypatch.setattr(sinks, "_autoloaded", False)
    before = (list(sinks._starts), list(sinks._ends))
    yield
    bt.disable()
    sinks._starts[:], sinks._ends[:] = before


def opt_in(monkeypatch):
    monkeypatch.setenv(sinks.BRAINTRUST_VAR, "1")
    monkeypatch.setenv(bt.KEY_VAR, "fake-braintrust-key")


def chat(steps):
    book = RulesBook(MemoryStore(), clock=lambda: NOW)
    return ChatSession("t", Oracle(steps).model(), book, clock=lambda: NOW)


def say(session, text):
    session.send(text)
    deadline = time.monotonic() + 10
    while session.status != "idle":
        assert session.status != "error", session.error
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.01)


def everything_sent(logger):
    return json.dumps([[s.name, s.event] for s in logger.spans], default=str)


# Spans per turn


def test_each_chat_turn_is_one_trace_with_its_model_and_tool_calls(monkeypatch):
    opt_in(monkeypatch)
    logger = FakeLogger()
    sink = bt.enable_from_env(make_logger=lambda: logger)
    session = chat([[QUOTE], "The jacket is $84.14 at Uniqlo.", "You're welcome."])
    say(session, "Find me a black jacket in M")
    say(session, "Thanks")
    sink.close()

    first, second = logger.roots
    assert (first.name, first.type) == ("chat turn", "task")
    assert first.event["input"] == {"message": "Find me a black jacket in M"}
    assert first.event["output"] == {"reply": "The jacket is $84.14 at Uniqlo."}
    assert second.event["input"] == {"message": "Thanks"}
    assert second.event["output"] == {"reply": "You're welcome."}
    assert first.event["metadata"]["turn"] == 0 and second.event["metadata"]["turn"] == 1
    assert first.event["metadata"]["chat_session"] == second.event["metadata"]["chat_session"]
    assert first.event["metadata"]["stop"] == "done"

    llm = [c for c in first.children if c.type == "llm"]
    (tool,) = [c for c in first.children if c.type == "tool"]
    assert len(llm) == 2 and [c.type for c in second.children] == ["llm"]
    assert set(llm[0].event["metrics"]) >= {"prompt_tokens", "completion_tokens", "tokens"}
    assert llm[0].event["output"]["tool_calls"][0]["tool"] == "apparel_quote"
    assert llm[1].event["output"] == {"text": "The jacket is $84.14 at Uniqlo."}
    assert tool.name == "execute_tool apparel_quote"
    assert tool.event["input"]["sku"] == "uld-jacket" and "uld-jacket" in tool.event["output"]
    for span in logger.spans:
        assert span.start_time is not None and span.end_time >= span.start_time
    assert logger.flushes == 1


def test_values_are_cut_to_about_two_kilobytes():
    logger = FakeLogger()
    sink = bt.TurnSink(lambda: logger)
    sink.unregister = sinks.register(sink.on_end, sink.on_start)
    tracer = Tracer()
    search = {
        "gen_ai.operation.name": "execute_tool",
        "gen_ai.tool.name": "search",
        "gen_ai.tool.call.arguments": {"q": "x" * 50},
        "gen_ai.tool.call.result": "y" * 10_000,
    }
    root = {"gen_ai.operation.name": "invoke_agent"}
    with tracer.span("invoke_agent x", root), tracer.span("execute_tool search", search):
        pass
    sink.close()
    (tool,) = logger.roots[0].children
    assert tool.event["input"] == {"q": "x" * 50}
    assert len(tool.event["output"]) < bt.MAX_CHARS + 50
    assert tool.event["output"].endswith(f"[{10_000 - bt.MAX_CHARS} more characters]")


def test_spans_outside_an_agent_turn_are_not_sent():
    logger = FakeLogger()
    sink = bt.TurnSink(lambda: logger)
    sink.unregister = sinks.register(sink.on_end, sink.on_start)
    tracer = Tracer()
    with tracer.span("monitor.trigger price", {"steward.monitor.rule": "price"}):
        pass
    sink.close()
    assert logger.spans == []


# Opt-in only


def test_off_by_default_registers_nothing(monkeypatch):
    monkeypatch.setenv(bt.KEY_VAR, "fake-braintrust-key")  # a key alone is not an opt-in
    ends = list(sinks._ends)
    Tracer()
    assert sinks._ends == ends
    assert bt.enable_from_env(make_logger=FakeLogger) is None


def test_the_opt_in_without_a_key_warns_and_stays_off(monkeypatch, caplog):
    monkeypatch.setenv(sinks.BRAINTRUST_VAR, "1")
    with caplog.at_level(logging.WARNING):
        assert bt.enable_from_env(make_logger=FakeLogger) is None
    assert bt.KEY_VAR in caplog.text


def test_the_first_tracer_enables_it_from_the_environment(monkeypatch, capsys):
    opt_in(monkeypatch)
    logger = FakeLogger()
    calls = []

    def init_logger(**kw):
        calls.append(kw)
        return logger

    monkeypatch.setitem(sys.modules, "braintrust", types.SimpleNamespace(init_logger=init_logger))
    session = chat(["Hello."])
    say(session, "hi")
    bt.disable()
    assert calls == [{"project": "steward-cs329z", "set_current": False}]
    assert logger.roots[0].event["output"] == {"reply": "Hello."}
    assert "Tracing chat turns to Braintrust" in capsys.readouterr().err


def test_without_the_sdk_tracing_stays_off_and_the_chat_works(monkeypatch, caplog):
    opt_in(monkeypatch)
    monkeypatch.setitem(sys.modules, "braintrust", None)  # importing it would raise
    with caplog.at_level(logging.WARNING):
        session = chat(["Hello."])
        say(session, "hi")
    assert "braintrust==0.52.0" in caplog.text
    assert bt._sink is None and session.agent.history[-1]["content"][0]["text"] == "Hello."


# Failures stay silent


@pytest.mark.parametrize("where", ["login", "upload"])
def test_a_braintrust_failure_never_breaks_a_chat_and_warns_once(monkeypatch, caplog, where):
    opt_in(monkeypatch)

    class Broken(FakeLogger):
        def start_span(self, **kw):
            raise ConnectionError("braintrust is down")

    def make_logger():
        if where == "login":
            raise PermissionError("bad key")
        return Broken()

    sink = bt.enable_from_env(make_logger=make_logger)
    with caplog.at_level(logging.WARNING):
        session = chat(["One.", "Two.", "Three."])
        for text in ("a", "b", "c"):
            say(session, text)
        sink.close()
    warnings = [r for r in caplog.records if "Braintrust tracing failed" in r.getMessage()]
    assert len(warnings) == 1
    assert session.status == "idle" and session.error is None


def test_a_sink_that_raises_is_logged_once_and_the_tracer_carries_on(caplog):
    def broken(tracer, span):
        raise RuntimeError("sink bug")

    unregister = sinks.register(broken, on_start=broken)
    try:
        tracer = Tracer()
        with caplog.at_level(logging.WARNING):
            for _ in range(3):
                with tracer.span("step") as span:
                    span.update({"ok": True})
        assert len(tracer.spans) == 3 and all(s.status == "ok" for s in tracer.spans)
        assert caplog.text.count("trace sink") == 1
    finally:
        unregister()


# Redaction


def test_key_shaped_values_headers_and_environment_are_never_sent():
    logger = FakeLogger()
    sink = bt.TurnSink(lambda: logger)
    sink.unregister = sinks.register(sink.on_end, sink.on_start)
    tracer = Tracer()
    root = {"gen_ai.operation.name": "invoke_agent", bt.INPUT_ATTR: f"my key is {SECRET}"}
    with tracer.span("invoke_agent x", root):
        with tracer.span(
            "execute_tool fetch",
            {
                "gen_ai.operation.name": "execute_tool",
                "gen_ai.tool.name": "fetch",
                "gen_ai.tool.call.arguments": {"url": "https://example.test"},
                "gen_ai.tool.call.result": f"Authorization: Bearer {SECRET}",
                "http.request.header.x-trace": "abc",
                "process.environ": {"HOME": "/Users/someone"},
            },
        ):
            pass
        with tracer.span("mandate.check", {"steward.merchant": "uniqlo", "api_key": "short"}):
            pass
    sink.close()

    sent = everything_sent(logger)
    assert SECRET not in sent and "/Users/someone" not in sent and "short" not in sent
    (turn,) = logger.roots
    assert turn.event["input"] == {"message": bt.REDACTED}
    fetch, mandate = turn.children
    assert fetch.event["input"] == {"url": "https://example.test"}
    assert "output" in fetch.event and fetch.event["output"] is None
    assert sorted(fetch.event["metadata"]["redacted"]) == [
        "gen_ai.tool.call.result",
        "http.request.header.x-trace",
        "process.environ",
    ]
    assert mandate.event["metadata"]["steward.merchant"] == "uniqlo"
    assert mandate.event["metadata"]["redacted"] == ["api_key"]
