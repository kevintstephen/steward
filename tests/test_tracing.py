from datetime import UTC, datetime

from test_agent import TASK, demo_script

from steward.eval.runner import run_episode
from steward.tracing.show import describe, load, main, render
from steward.tracing.tracer import Span

T = datetime(2026, 11, 2, 17, 0, tzinfo=UTC)


def span(name, parent=None, status="ok", **attributes):
    return Span(
        span_id=0, parent_id=parent, name=name, sim_start=T, status=status, attributes=attributes
    )


def demo_trace(tmp_path):
    path = tmp_path / "demo.trace.jsonl"
    run_episode(TASK, demo_script()).tracer.write_jsonl(path)
    return path


def test_demo_trace_prints_as_a_nested_tree(tmp_path):
    lines = render(load(demo_trace(tmp_path)), width=None).splitlines()
    assert lines[0] == "11-02 09:00:00  agent steward: done after 4 steps"
    tools = [line.split("tool ")[1].split("(")[0] for line in lines if "tool " in line]
    assert tools == ["memory_read", "calendar_search", "hotel_quote", "checkout"]
    checkout = next(i for i, line in enumerate(lines) if "tool checkout(" in line)
    assert lines[checkout + 1].endswith(
        "│  ├─ mandate escalate: hotels-r-us $960.00 (above approval threshold)"
    )
    assert lines[checkout + 2].endswith("│  └─ user approved")
    assert lines[-1].endswith(
        '└─ model scripted: "Booked The Midtown Arbor for Nov 10-13, $960 total."'
    )


def test_long_lines_are_cut_unless_full(tmp_path, capsys):
    path = demo_trace(tmp_path)
    main([str(path)])
    cut = capsys.readouterr().out.splitlines()
    assert cut[0] == "demo.trace.jsonl: 11 spans"
    assert max(len(line) for line in cut) == 120 and any(line.endswith("…") for line in cut)
    main([str(path), "--full"])
    full = capsys.readouterr().out
    assert "…" not in full and '"nyc_hotel": "hotel-midtown-arbor"' in full


def test_model_call_shows_tokens_and_text_but_not_thinking():
    s = span(
        "chat claude",
        **{
            "gen_ai.operation.name": "chat",
            "gen_ai.request.model": "claude-sonnet-5-5",
            "gen_ai.usage.input_tokens": 1200,
            "gen_ai.usage.output_tokens": 45,
            "steward.output": [
                {"type": "thinking", "thinking": "secret plan"},
                {"type": "text", "text": "Your trip\n moved."},
            ],
        },
    )
    assert describe(s) == 'model claude-sonnet-5-5 (1200 in, 45 out): "Your trip moved."'


def test_failed_tool_and_monitor_trigger_and_unknown_spans():
    failed = span(
        "execute_tool checkout",
        **{
            "gen_ai.operation.name": "execute_tool",
            "gen_ai.tool.name": "checkout",
            "gen_ai.tool.call.arguments": {"quote_id": "q-9"},
            "gen_ai.tool.call.result": "quote_expired: quote q-9 expired",
            "steward.is_error": True,
        },
    )
    assert (
        describe(failed)
        == 'tool checkout({"quote_id": "q-9"}) ✗ → quote_expired: quote q-9 expired'
    )
    trigger = span(
        "monitor.trigger booking_trip_mismatch",
        **{"steward.monitor.rule": "booking_trip_mismatch", "steward.monitor.action": "ask"},
    )
    assert describe(trigger) == "monitor booking_trip_mismatch → ask"
    assert describe(span("custom", status="error", k=1)) == "custom ✗ [k=1]"
