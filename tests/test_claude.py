import re
from pathlib import Path

import pytest

from steward.agent.model import DEFAULT_MODEL
from steward.eval.claude import OPENROUTER_MODEL, MissingKeyError, claude_model, describe

EXAMPLE = Path(__file__).parent.parent / ".env.example"


def test_a_course_key_routes_claude_through_openrouter(monkeypatch):
    # The Claude app exports ANTHROPIC_BASE_URL in its shells; the explicit endpoint wins.
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://api.anthropic.com")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-v1-mine-abcd")
    model = claude_model()
    assert model.name == OPENROUTER_MODEL and model.fallbacks is False
    assert str(model.client.base_url).startswith("https://openrouter.ai/api")
    assert model.client.auth_headers["Authorization"] == "Bearer sk-or-v1-mine-abcd"
    assert claude_model("anthropic/claude-haiku-5.5", fallbacks=True).fallbacks is False
    line = describe(model)
    assert line.endswith(f"ending ...abcd, model {OPENROUTER_MODEL}") and "mine" not in line


def test_without_a_course_key_nothing_changes(monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    model = claude_model()
    assert model.name == DEFAULT_MODEL and model.fallbacks is True
    assert describe(model) == f"Claude via Anthropic (ANTHROPIC_API_KEY), model {DEFAULT_MODEL}"


def test_the_committed_example_holds_no_key():
    text = EXAMPLE.read_text()
    assert not re.search(r"sk-(?:or|ant)-", text)
    assert all(line.endswith("=") for line in text.splitlines() if "_KEY=" in line)


def test_no_key_fails_before_any_call_with_what_to_do(monkeypatch, capsys):
    for name in ("OPENROUTER_API_KEY", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(MissingKeyError, match="Copy .env.example to .env"):
        claude_model()
    from steward.eval.experiment import main

    tasks = str(Path(__file__).parent.parent / "tasks" / "dev" / "hotel-nyc-usual.yaml")
    with pytest.raises(SystemExit):
        main(
            [
                tasks,
                "--agent",
                "claude",
                "--cost-cap",
                "1",
                "--price-in",
                "1",
                "--price-out",
                "1",
                "--out",
                "unused",
            ]
        )
    assert "No API key set" in capsys.readouterr().err
