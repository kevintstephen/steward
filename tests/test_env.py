import os
import re
from pathlib import Path

import pytest

from steward.agent.model import DEFAULT_MODEL
from steward.eval.env import (
    default_model,
    describe_credentials,
    fallbacks_default,
    find_env,
    load_env,
    make_client,
)

EXAMPLE = Path(__file__).parent.parent / ".env.example"
NAMES = (
    "OPENROUTER_API_KEY",
    "STEWARD_API_BASE",
    "STEWARD_API_KEY",
    "STEWARD_MODEL",
    "STEWARD_FALLBACKS",
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "STRIPE_TEST_SECRET_KEY",
)


@pytest.fixture(autouse=True)
def clean_env():
    saved = {name: os.environ.pop(name) for name in NAMES if name in os.environ}
    yield
    for name in NAMES:  # load_env sets these directly, so monkeypatch can't undo them
        os.environ.pop(name, None)
    os.environ.update(saved)


def test_the_shell_wins_and_the_file_fills_the_rest(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text(
        "# a comment\n"
        "\n"
        "OPENROUTER_API_KEY=file-key-1234\n"
        'export STEWARD_API_BASE="https://openrouter.ai/api"\n'
        "STEWARD_API_KEY=${OPENROUTER_API_KEY}\n"
        "STEWARD_MODEL='anthropic/claude-sonnet-5.5'\n"
    )
    monkeypatch.setenv("OPENROUTER_API_KEY", "shell-key-9999")
    assert load_env(env) == env
    assert os.environ["OPENROUTER_API_KEY"] == "shell-key-9999"  # never overridden
    assert os.environ["STEWARD_API_KEY"] == "shell-key-9999"  # expands from the shell
    assert os.environ["STEWARD_API_BASE"] == "https://openrouter.ai/api"
    assert default_model() == "anthropic/claude-sonnet-5.5"


def test_find_env_stops_at_the_repo_root(tmp_path):
    (tmp_path / "pyproject.toml").write_text("")
    nested = tmp_path / "a" / "b"
    nested.mkdir(parents=True)
    assert find_env(nested) is None
    (tmp_path / ".env").write_text("X=1\n")
    assert find_env(nested) == tmp_path / ".env"


def test_fallbacks_are_off_away_from_anthropic(monkeypatch):
    assert fallbacks_default() is True
    monkeypatch.setenv("STEWARD_API_BASE", "https://openrouter.ai/api")
    assert fallbacks_default() is False
    monkeypatch.setenv("STEWARD_FALLBACKS", "1")
    assert fallbacks_default() is True
    monkeypatch.setenv("STEWARD_FALLBACKS", "off")
    assert fallbacks_default() is False


def test_the_client_ignores_a_tools_anthropic_base_url(monkeypatch):
    # The Claude app and other coding tools export ANTHROPIC_BASE_URL in their shells.
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://api.anthropic.com")
    assert make_client() is None  # no STEWARD_API_BASE: ClaudeModel builds the SDK default
    monkeypatch.setenv("STEWARD_API_BASE", "https://openrouter.ai/api")
    with pytest.raises(ValueError, match="STEWARD_API_KEY is empty"):
        make_client()
    monkeypatch.setenv("STEWARD_API_KEY", "sk-or-v1-mine-abcd")
    client = make_client()
    assert str(client.base_url).startswith("https://openrouter.ai/api")
    assert client.auth_headers["Authorization"] == "Bearer sk-or-v1-mine-abcd"


def test_the_run_names_the_endpoint_and_only_the_keys_last_four(monkeypatch):
    assert default_model() == DEFAULT_MODEL
    assert "no key set" in describe_credentials()
    monkeypatch.setenv("STEWARD_API_BASE", "https://openrouter.ai/api")
    monkeypatch.setenv("STEWARD_API_KEY", "sk-or-v1-secretsecret-abcd")
    line = describe_credentials()
    assert line == "Calling openrouter.ai with STEWARD_API_KEY ending ...abcd"
    assert "secret" not in line


def test_the_committed_example_holds_no_key_and_routes_through_openrouter(monkeypatch):
    text = EXAMPLE.read_text()
    assert not re.search(r"sk-(?:or|ant)-", text)
    for line in text.splitlines():
        if line.startswith(("OPENROUTER_API_KEY=", "ANTHROPIC_API_KEY=", "OPENAI_API_KEY=")):
            assert line.endswith("="), line
    monkeypatch.setenv("OPENROUTER_API_KEY", "mine-0001")
    load_env(EXAMPLE)
    assert os.environ["STEWARD_API_KEY"] == "mine-0001"
    assert fallbacks_default() is False
    assert describe_credentials().endswith("...0001")
