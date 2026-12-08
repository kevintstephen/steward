"""Shared test setup: the paid-run ledger goes to a temporary folder, never the repo's runs/."""

import pytest

from steward.eval import budget


@pytest.fixture(autouse=True)
def _private_ledger(monkeypatch, tmp_path_factory):
    monkeypatch.setattr(budget, "LEDGER_PATH", tmp_path_factory.mktemp("ledger") / "paid.jsonl")
