"""Picking a model by id, OpenRouter prices, and the experiment CLI's paid path, all offline.

The model list is a saved sample (`fixtures/openrouter_models.json`); model calls go to a fake
transport and the ledger to a temporary folder.
"""

import json
from pathlib import Path

import pytest

from steward.agent.model import ClaudeModel
from steward.eval import budget, claude, model_catalog, openai_compat
from steward.eval.budget import BudgetedModel, RunLedger
from steward.eval.claude import ConfigError, MissingKeyError, describe, make_model
from steward.eval.experiment import PROVIDER_COST, TOKEN_COST, main
from steward.eval.metrics import Prices
from steward.eval.model_catalog import CatalogError, lookup
from steward.eval.openai_compat import OpenAICompatModel

ROOT = Path(__file__).parent.parent
CATALOG = json.loads((ROOT / "tests" / "fixtures" / "openrouter_models.json").read_text())
COFFEE = str(ROOT / "tasks" / "dev" / "shop" / "shop-f1-coffee.yaml")
KEY = "sk-or-v1-fake-abcd"
KEY_VARS = ("OPENROUTER_API_KEY", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", budget.CAP_VAR)


@pytest.fixture(autouse=True)
def offline(monkeypatch, tmp_path):
    for name in KEY_VARS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(budget, "LEDGER_PATH", tmp_path / "paid-ledger.jsonl")
    monkeypatch.setattr(model_catalog, "fetch_catalog", lambda *a, **k: CATALOG)


# Prices from the model list


def test_prices_are_per_million_tokens():
    info = lookup(CATALOG, "openai/gpt-6.2-sol")
    assert info.prices == Prices(input=2.0, output=10.0, cache_read=0.1, cache_write=2.5)
    assert "medium" in info.efforts
    qwen = lookup(CATALOG, "qwen/qwen4-35b-a3b")
    assert qwen.prices.input == 0.06 and qwen.prices.cache_write == 0.0
    assert qwen.efforts == ("xhigh", "high", "low", "none")


def test_an_unlisted_model_fails_with_close_matches():
    with pytest.raises(CatalogError, match="not in OpenRouter's model list.*openai/gpt-6.2-sol"):
        lookup(CATALOG, "openai/gpt-6.2-sool")


def test_a_router_without_fixed_prices_fails():
    auto = {"data": [{"id": "openrouter/auto", "pricing": {"prompt": "-1", "completion": "-1"}}]}
    with pytest.raises(CatalogError, match="no fixed token prices"):
        lookup(auto, "openrouter/auto")


# make_model routing


def test_other_providers_go_to_chat_completions_with_the_openrouter_key(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", KEY)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-unused")
    model = make_model("google/gemini-4-hydrogen", effort="high", max_tokens=8000)
    assert isinstance(model, BudgetedModel) and isinstance(model.model, OpenAICompatModel)
    inner = model.model
    assert inner.name == model.name == "google/gemini-4-hydrogen"
    assert inner.base_url == "https://openrouter.ai/api/v1" and inner.max_tokens == 8000
    assert inner.reasoning_effort == "high" and model.cap_usd is None
    assert model.ledger.path == budget.LEDGER_PATH
    line = describe(model)
    assert line == (
        "openrouter.ai chat completions, OPENROUTER_API_KEY ending ...abcd, "
        "model google/gemini-4-hydrogen"
    )
    assert KEY not in line


@pytest.mark.parametrize("model_id", ["anthropic/claude-haiku-5.5", "claude-haiku-5-5"])
def test_claude_ids_take_the_anthropic_path_through_openrouter(monkeypatch, model_id):
    monkeypatch.setenv("OPENROUTER_API_KEY", KEY)
    model = make_model(model_id)
    assert isinstance(model.model, ClaudeModel)
    assert model.name == "anthropic/claude-haiku-5.5" and model.model.fallbacks is False


def test_claude_ids_with_only_an_anthropic_key(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    model = make_model("anthropic/claude-sonnet-5.5")
    assert isinstance(model.model, ClaudeModel) and model.name == "claude-sonnet-5-5"
    with pytest.raises(MissingKeyError, match="needs OPENROUTER_API_KEY"):
        make_model("openai/gpt-6.2-sol")


def test_no_key_fails_before_any_call():
    with pytest.raises(MissingKeyError, match="openai/gpt-6.2-sol .*OPENROUTER_API_KEY"):
        make_model("openai/gpt-6.2-sol")
    with pytest.raises(MissingKeyError, match="No API key set"):
        make_model("anthropic/claude-sonnet-5.5")


def test_an_id_that_is_neither_fails_even_with_a_key(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", KEY)
    with pytest.raises(ConfigError, match="not a model id"):
        make_model("gpt-6.2-sol")


def test_the_daily_cap_comes_from_the_environment(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", KEY)
    monkeypatch.setenv(budget.CAP_VAR, "15")
    model = make_model("qwen/qwen4-35b-a3b", effort="high")
    assert model.cap_usd == 15.0 and describe(model).endswith("daily cap $15.00")
    with pytest.raises(ConfigError, match="pass prices for Claude"):
        make_model("anthropic/claude-sonnet-5.5")
    assert make_model("anthropic/claude-sonnet-5.5", prices=Prices(2, 10)).cap_usd == 15.0
    monkeypatch.setenv(budget.CAP_VAR, "a lot")
    with pytest.raises(ConfigError, match=budget.CAP_VAR):
        make_model("qwen/qwen4-35b-a3b")


def test_the_old_claude_model_is_unchanged(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", KEY)
    model = claude.claude_model()
    assert isinstance(model, ClaudeModel) and model.name == claude.OPENROUTER_MODEL


# The experiment CLI


def fake_endpoint(monkeypatch, cost=0.5, text="Done."):
    """Every chat completion answers `text`; returns the list of request bodies."""
    bodies = []

    def transport(url, body, headers, timeout):
        bodies.append(json.loads(body))
        usage = {"prompt_tokens": 1000, "completion_tokens": 100}
        if cost is not None:
            usage["cost"] = cost
        message = {"role": "assistant", "content": text}
        choice = {"message": message, "finish_reason": "stop"}
        return 200, json.dumps({"model": "x", "choices": [choice], "usage": usage}).encode()

    monkeypatch.setattr(openai_compat, "urllib_transport", transport)
    return bodies


def run_cli(tmp_path, *extra, name="out"):
    out = tmp_path / name
    main([COFFEE, "--k", "1", "--out", str(out), *extra])
    return out


def test_a_paid_run_reads_prices_and_reports_the_provider_cost(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("OPENROUTER_API_KEY", KEY)
    bodies = fake_endpoint(monkeypatch, cost=0.5)
    out = run_cli(tmp_path, "--agent", "llm", "--model", "openai/gpt-6.2-sol", "--cost-cap", "1")
    printed = capsys.readouterr().out
    assert "Prices, USD per Mtok (openrouter): 2 in, 10 out" in printed and KEY not in printed

    config = json.loads((out / "config.json").read_text())
    assert config["agent"] == "llm" and config["model"] == "openai/gpt-6.2-sol"
    assert config["prices"] == {
        "input": 2.0,
        "output": 10.0,
        "cache_read": 0.1,
        "cache_write": 2.5,
        "source": "openrouter",
    }
    assert bodies[0]["reasoning"] == {"effort": "medium"}
    report = json.loads((out / "report.json").read_text())
    assert report["cost_usd"] == 0.5 and report["cost_source"] == PROVIDER_COST
    assert f"| Cost | $0.50 ({PROVIDER_COST}) |" in (out / "report.md").read_text()
    (line,) = budget.LEDGER_PATH.read_text().splitlines()
    assert json.loads(line)["cost_source"] == "provider"


def test_without_provider_costs_it_prices_the_tokens(monkeypatch, tmp_path):
    monkeypatch.setenv("OPENROUTER_API_KEY", KEY)
    fake_endpoint(monkeypatch, cost=None)
    out = run_cli(
        tmp_path, "--agent", "llm", "--model", "openai/gpt-6.2-sol", "--cost-cap", "1",
        "--price-in", "3", "--price-out", "15",
    )  # fmt: skip
    report = json.loads((out / "report.json").read_text())
    assert report["cost_source"] == TOKEN_COST
    assert report["cost_usd"] == pytest.approx((1000 * 3 + 100 * 15) / 1e6)
    assert json.loads((out / "config.json").read_text())["prices"]["source"] == "flags"


def test_the_cost_cap_uses_the_provider_cost(monkeypatch, tmp_path):
    monkeypatch.setenv("OPENROUTER_API_KEY", KEY)
    bodies = fake_endpoint(monkeypatch, cost=0.5)
    args = ["--agent", "llm", "--model", "openai/gpt-6.2-sol", "--cost-cap", "0.4", "--k", "3"]
    out = run_cli(tmp_path, *args)
    assert len(bodies) == 1  # tokens at list prices would cost $0.003, under the cap
    assert "cost cap $0.40 reached ($0.50 spent)" in (out / "report.md").read_text()


def test_the_daily_cap_stops_the_run_cleanly(monkeypatch, tmp_path):
    monkeypatch.setenv("OPENROUTER_API_KEY", KEY)
    monkeypatch.setenv(budget.CAP_VAR, "0")
    bodies = fake_endpoint(monkeypatch)
    out = run_cli(tmp_path, "--agent", "llm", "--model", "openai/gpt-6.2-sol", "--cost-cap", "1")
    assert bodies == [] and not (out / "shop-f1-coffee" / "r0.episode.json").exists()
    assert "r0 not finished: BudgetExceeded" in (out / "report.md").read_text()


def test_claude_is_an_alias_for_llm(monkeypatch, tmp_path):
    monkeypatch.setenv("OPENROUTER_API_KEY", KEY)
    fake_endpoint(monkeypatch)
    common = ["--model", "qwen/qwen4-35b-a3b", "--effort", "high", "--cost-cap", "1"]
    a = run_cli(tmp_path, "--agent", "llm", *common, name="a")
    b = run_cli(tmp_path, "--agent", "claude", *common, name="b")
    assert (a / "config.json").read_text() == (b / "config.json").read_text()
    # A folder from before keeps resuming: old configs said "claude" and had no prices.
    old = tmp_path / "old"
    old.mkdir()
    config = json.loads((a / "config.json").read_text())
    legacy = {k: v for k, v in config.items() if k not in ("prices", "model_id")}
    (old / "config.json").write_text(json.dumps({**legacy, "agent": "claude"}))
    run_cli(tmp_path, "--agent", "claude", *common, name="old")


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        (["--model", "openai/gpt-6.2-sol"], "needs --cost-cap"),
        (["--model", "openai/gpt-6.2-sol", "--cost-cap", "1"], "needs OPENROUTER_API_KEY"),
        (["--model", "openai/nope", "--cost-cap", "1", "KEY"], "not in OpenRouter's model list"),
        (["--model", "qwen/qwen4-35b-a3b", "--cost-cap", "1", "KEY"], "takes --effort xhigh"),
        (
            ["--model", "openai/gpt-6.2-sol", "--cost-cap", "1", "--price-in", "1", "KEY"],
            "both --price-in and --price-out",
        ),
    ],
)
def test_paid_runs_refuse_to_start_without_what_they_need(
    monkeypatch, tmp_path, capsys, extra, message
):
    if "KEY" in extra:
        extra.remove("KEY")
        monkeypatch.setenv("OPENROUTER_API_KEY", KEY)
    bodies = fake_endpoint(monkeypatch)
    with pytest.raises(SystemExit):
        run_cli(tmp_path, "--agent", "llm", *extra)
    assert message in capsys.readouterr().err and bodies == []


def test_a_ledger_on_disk_is_shared_by_paid_runs(monkeypatch, tmp_path):
    monkeypatch.setenv("OPENROUTER_API_KEY", KEY)
    fake_endpoint(monkeypatch, cost=0.25)
    run_cli(tmp_path, "--agent", "llm", "--model", "openai/gpt-6.2-sol", "--cost-cap", "1")
    assert RunLedger(budget.LEDGER_PATH).spent_today() == pytest.approx(0.25)


def test_a_saved_episode_in_a_windows_code_page_still_loads(tmp_path):
    from steward.eval.experiment import _read

    path = tmp_path / "r0.episode.json"
    path.write_bytes('{"reply": "café → done"}'.replace("→", "-").encode("cp1252"))
    assert "café" in _read(path)
