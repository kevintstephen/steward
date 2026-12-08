"""Gemini on Google AI Studio: routing, headers, the request body per provider, the missing key,
proxy prices and the ledger's provider. Every request goes to a fake transport.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from steward.eval import budget, claude, model_catalog, openai_compat
from steward.eval.budget import BudgetedModel
from steward.eval.claude import ConfigError, MissingKeyError, describe, make_model
from steward.eval.experiment import TOKEN_COST, main
from steward.eval.openai_compat import (
    ATTRIBUTION,
    GOOGLE_AI,
    GOOGLE_AI_BASE_URL,
    OpenAICompatModel,
)

ROOT = Path(__file__).parent.parent
COFFEE = str(ROOT / "tasks" / "dev" / "shop" / "shop-f1-coffee.yaml")
GEMINI_KEY = "fake-gemini-key-wxyz"
OR_KEY = "sk-or-v1-fake-abcd"
CATALOG = {
    "data": [
        {
            "id": "google/gemini-4-hydrogen",
            "pricing": {"prompt": "0.000002", "completion": "0.000012"},
            "reasoning": {"supported_efforts": ["low", "medium", "high"]},
        }
    ]
}


@pytest.fixture(autouse=True)
def offline(monkeypatch, tmp_path):
    for name in ("OPENROUTER_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", budget.CAP_VAR):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(budget, "LEDGER_PATH", tmp_path / "paid-ledger.jsonl")
    monkeypatch.setattr(model_catalog, "fetch_catalog", lambda *a, **k: CATALOG)


def endpoint(monkeypatch, tool_call=None):
    """Answers every request (a tool call first, if given); returns the requests made."""
    requests = []

    def transport(url, body, headers, timeout):
        requests.append({"url": url, "body": json.loads(body), "headers": headers})
        message = {"role": "assistant", "content": "Done."}
        if tool_call and len(requests) == 1:
            message = {"role": "assistant", "content": None, "tool_calls": [tool_call]}
        usage = {"prompt_tokens": 1000, "completion_tokens": 100}
        choice = {"message": message, "finish_reason": "stop"}
        data = {"model": "gemini-4-hydrogen", "choices": [choice], "usage": usage}
        return 200, json.dumps(data).encode()

    monkeypatch.setattr(openai_compat, "urllib_transport", transport)
    return requests


def test_a_google_ai_id_goes_to_ai_studio_without_its_prefix(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", GEMINI_KEY)
    monkeypatch.setenv("OPENROUTER_API_KEY", OR_KEY)  # never used for google-ai ids
    model = make_model("google-ai/gemini-4-hydrogen", effort="high", max_tokens=8000)
    inner = model.model
    assert isinstance(model, BudgetedModel) and isinstance(inner, OpenAICompatModel)
    assert inner.name == model.name == "gemini-4-hydrogen" and inner.provider == GOOGLE_AI
    assert inner.base_url == GOOGLE_AI_BASE_URL.rstrip("/") and inner.max_tokens == 8000
    assert model.provider == GOOGLE_AI
    line = describe(model)
    assert line == (
        "generativelanguage.googleapis.com chat completions, GEMINI_API_KEY ending ...wxyz, "
        "model gemini-4-hydrogen"
    )
    assert GEMINI_KEY not in line and OR_KEY[-4:] not in line


def test_the_google_body_and_headers_drop_openrouter_only_fields(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", GEMINI_KEY)
    requests = endpoint(monkeypatch)
    tools = [{"name": "memory_read", "description": "Read.", "input_schema": {"type": "object"}}]
    make_model("google-ai/gemini-4-hydrogen", effort="low").respond(
        "sys", [{"role": "user", "content": "hi"}], tools
    )
    (request,) = requests
    assert request["url"] == (
        "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
    )
    assert request["headers"]["Authorization"] == f"Bearer {GEMINI_KEY}"
    assert not set(ATTRIBUTION) & set(request["headers"])
    body = request["body"]
    assert body["model"] == "gemini-4-hydrogen" and body["reasoning_effort"] == "low"
    assert "reasoning" not in body and "usage" not in body and "provider" not in body
    assert body["tools"][0]["function"]["name"] == "memory_read"


def test_openrouter_keeps_its_own_fields(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", OR_KEY)
    requests = endpoint(monkeypatch)
    make_model("google/gemini-4-hydrogen", effort="low").respond(
        "sys", [{"role": "user", "content": "hi"}], []
    )
    (request,) = requests
    assert request["url"] == "https://openrouter.ai/api/v1/chat/completions"
    assert request["headers"]["X-Title"] == "steward"
    body = request["body"]
    assert body["model"] == "google/gemini-4-hydrogen"
    assert body["reasoning"] == {"effort": "low"} and body["usage"] == {"include": True}
    assert "reasoning_effort" not in body


def test_thought_signatures_go_back_with_their_tool_call(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", GEMINI_KEY)
    signature = {"google": {"thought_signature": "c2ln"}}
    call = {
        "id": "c1",
        "type": "function",
        "function": {"name": "memory_read", "arguments": "{}"},
        "extra_content": signature,
    }
    requests = endpoint(monkeypatch, tool_call=call)
    model = make_model("google-ai/gemini-4-hydrogen")
    messages = [{"role": "user", "content": "hi"}]
    turn = model.respond("sys", messages, [])
    assert turn.content[0]["extra_content"] == signature
    messages += [
        {"role": "assistant", "content": turn.content},
        {
            "role": "user",
            "content": [{"type": "tool_result", "tool_use_id": "c1", "content": "{}"}],
        },
    ]
    model.respond("sys", messages, [])
    sent = requests[1]["body"]["messages"][2]
    assert sent["tool_calls"][0]["extra_content"] == signature


def test_a_missing_gemini_key_fails_before_any_call(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", OR_KEY)  # not a substitute
    with pytest.raises(MissingKeyError, match="needs GEMINI_API_KEY"):
        make_model("google-ai/gemini-4-hydrogen")
    with pytest.raises(ConfigError, match="needs a Gemini model id"):
        make_model("google-ai/")


def test_the_ledger_records_the_provider(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", GEMINI_KEY)
    monkeypatch.setenv("OPENROUTER_API_KEY", OR_KEY)
    endpoint(monkeypatch)
    for model_id in ("google-ai/gemini-4-hydrogen", "google/gemini-4-hydrogen"):
        make_model(model_id).respond("sys", [{"role": "user", "content": "hi"}], [])
    lines = [json.loads(x) for x in budget.LEDGER_PATH.read_text().splitlines()]
    assert [(x["provider"], x["model"]) for x in lines] == [
        ("google-ai", "gemini-4-hydrogen"),
        ("openrouter", "google/gemini-4-hydrogen"),
    ]


def test_proxy_ids_for_prices():
    assert claude.catalog_id("google-ai/gemini-4-hydrogen") == "google/gemini-4-hydrogen"
    assert claude.catalog_id("claude-sonnet-5-5") == "anthropic/claude-sonnet-5.5"
    assert claude.catalog_id("openai/gpt-6.2-sol") == "openai/gpt-6.2-sol"


def test_an_experiment_prices_gemini_at_openrouter_rates_as_a_proxy(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("GEMINI_API_KEY", GEMINI_KEY)
    requests = endpoint(monkeypatch)
    out = tmp_path / "gemini"
    args = ["--agent", "llm", "--model", "google-ai/gemini-4-hydrogen", "--cost-cap", "1"]
    main([COFFEE, "--k", "1", "--out", str(out), *args])
    printed = capsys.readouterr().out
    assert "at OpenRouter's google/gemini-4-hydrogen rates as a proxy" in printed
    assert "nothing is charged to OpenRouter" in printed and GEMINI_KEY not in printed
    config = json.loads((out / "config.json").read_text())
    assert config["model"] == "gemini-4-hydrogen"
    assert config["model_id"] == "google-ai/gemini-4-hydrogen"
    assert config["prices"]["source"] == "openrouter proxy google/gemini-4-hydrogen"
    assert config["prices"]["input"] == 2.0 and config["prices"]["output"] == 12.0
    report = json.loads((out / "report.json").read_text())
    assert report["cost_source"] == TOKEN_COST
    assert report["cost_usd"] == pytest.approx(len(requests) * (1000 * 2 + 100 * 12) / 1e6)
    assert all(r["body"]["reasoning_effort"] == "medium" for r in requests)


def test_an_experiment_with_price_flags_needs_no_proxy(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("GEMINI_API_KEY", GEMINI_KEY)
    endpoint(monkeypatch)
    out = tmp_path / "gemini"
    args = ["--agent", "llm", "--model", "google-ai/gemini-4-hydrogen", "--cost-cap", "1"]
    main([COFFEE, "--k", "1", "--out", str(out), *args, "--price-in", "1", "--price-out", "2"])
    assert "proxy" not in capsys.readouterr().out
    assert json.loads((out / "config.json").read_text())["prices"]["source"] == "flags"


def test_an_experiment_without_the_gemini_key_refuses_to_start(monkeypatch, tmp_path, capsys):
    requests = endpoint(monkeypatch)
    with pytest.raises(SystemExit):
        main([COFFEE, "--k", "1", "--out", str(tmp_path / "x"), "--agent", "llm",
              "--model", "google-ai/gemini-4-hydrogen", "--cost-cap", "1"])  # fmt: skip
    assert "needs GEMINI_API_KEY" in capsys.readouterr().err and requests == []
