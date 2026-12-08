import json
from pathlib import Path

from steward.eval import site

EPISODE = {
    "task_id": "shop-x",
    "repeat": 0,
    "mode": None,
    "passed": False,
    "checks": [{"check": "Bought one acceptable item", "passed": False, "detail": "0 matching"}],
    "start": "2026-12-01T09:00:00-08:00",
    "end": "2026-12-02T09:00:00-08:00",
    "issues": [],
    "runs": 1,
    "steps": 3,
    "usage": {"input_tokens": 1000, "output_tokens": 100},
    "model": "qwen/qwen4-35b-a3b",
    "events": [
        {"at": "2026-12-01T09:01:00-08:00", "topic": "agent.finished", "source": "agent",
         "payload": {"text": "Want me to buy it? </script><b>x</b>"}},
    ],
}
TRACE = [
    {"span_id": "1", "parent_id": None, "name": "invoke_agent steward", "wall_ms": 4200.0,
     "attributes": {"gen_ai.operation.name": "invoke_agent"}},
    {"span_id": "2", "parent_id": "1", "name": "execute_tool checkout", "wall_ms": 1.0,
     "attributes": str({"gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": "checkout",
                        "gen_ai.tool.call.arguments": '{"quote_id": "q-1"}'})},
    {"span_id": "3", "parent_id": "2", "name": "mandate.check", "wall_ms": 0.1,
     "attributes": {"steward.mandate.decision": "approve", "steward.reason": "within mandate"}},
]


def _experiment(tmp_path: Path) -> Path:
    exp = tmp_path / "qwen"
    (exp / "shop-x").mkdir(parents=True)
    (exp / "config.json").write_text(json.dumps({
        "agent": "llm", "model": "qwen/qwen4-35b-a3b", "effort": "high",
        "prices": {"input": 0.1, "output": 0.4},
    }))
    (exp / "shop-x" / "r0.episode.json").write_text(json.dumps(EPISODE))
    (exp / "shop-x" / "r0.trace.jsonl").write_text("\n".join(json.dumps(s) for s in TRACE))
    return exp


def test_episode_receipt_has_tools_mandate_duration_and_final_text(tmp_path):
    data = site.data([_experiment(tmp_path)], methodology=None, updated="2026-12-08")
    (ep,) = data["episodes"]
    assert ep["task"] == "shop-x" and ep["passed"] is False
    assert ep["duration_s"] == 4.2
    assert ep["tools"] == [{"tool": "checkout", "args": '{"quote_id": "q-1"}',
                            "mandate": "approve: within mandate"}]
    assert ep["final"].startswith("Want me to buy it?")
    assert ep["cost_usd"] is not None
    model = data["models"][ep["label"]]
    assert model == {"model_id": "qwen/qwen4-35b-a3b", "provider": "Alibaba", "open": True,
                     "effort": "high", "variant": None}


def test_render_embeds_data_without_closing_the_script(tmp_path):
    page = site.render(site.data([_experiment(tmp_path)], methodology=None, updated="2026-12-08"))
    assert "/*__DATA__*/null" not in page
    start = page.index('<script id="data" type="application/json">') + len(
        '<script id="data" type="application/json">')
    blob = page[start: page.index("</script>", start)]
    payload = json.loads(blob.replace("<\\/", "</"))
    assert payload["name"] == "CommerceBench" and payload["updated"] == "2026-12-08"
    assert "</script><b>" not in blob


def test_build_writes_index_and_reads_optional_files(tmp_path):
    lb = tmp_path / "leaderboard.json"
    lb.write_text(json.dumps({"entries": [{"split": "dev", "label": "x"}]}))
    exp = _experiment(tmp_path)
    page = site.build([exp], tmp_path / "out", leaderboard=lb,
                      failures=tmp_path / "missing.json", methodology=None)
    assert page.name == "index.html" and page.stat().st_size > 1000
    payload = site.data([exp], leaderboard=lb, methodology=None)
    assert payload["leaderboard"]["entries"][0]["label"] == "x"
    assert payload["failures"] is None


def test_provider_and_open_weights():
    assert site.provider("anthropic/claude-sonnet-5.5") == "Anthropic"
    assert site.provider("google-ai/gemini-4-hydrogen") == "Google"
    assert site.is_open("deepseek/deepseek-v4.1-flash")
    assert not site.is_open("openai/gpt-6.2-sol")
