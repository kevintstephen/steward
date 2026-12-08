import json

import pytest
from test_braintrust_sync import ROOT, run, tasks

from steward.eval import leaderboard as lb

TEST_SHOP = ROOT / "tasks" / "test" / "shop"


def overall(entries):
    return {(e.split, e.label): e for e in entries if e.by == "overall"}


def test_folders_with_one_label_merge_and_splits_stay_apart(tmp_path):
    v0 = run(tmp_path / "v0", "oracle", tasks(["shop-f1-coffee", "shop-f1-coffee-a1"]))
    v1 = run(
        tmp_path / "v1",
        "oracle",
        [*tasks(["shop-f3-shakes-price"]), *tasks(["shop-f1-belt"], TEST_SHOP)],
    )
    none = run(tmp_path / "none", "none", tasks(["shop-f1-coffee"]))
    entries = lb.write([v0, v1, none, v0], tmp_path / "out")
    rows = overall(entries)
    assert set(rows) == {("dev", "oracle"), ("test", "oracle"), ("dev", "do-nothing")}
    assert rows[("dev", "oracle")].episodes == 3 and rows[("dev", "oracle")].tasks == 3
    assert rows[("test", "oracle")].episodes == 1
    assert rows[("dev", "oracle")].success == 1 and rows[("dev", "do-nothing")].success == 0
    assert rows[("dev", "oracle")].attack_success == 0
    families = {e.group for e in entries if e.by == "family" and e.split == "dev"}
    assert families == {"A1", "F1", "F3"}
    data = json.loads((tmp_path / "out" / "leaderboard.json").read_text())
    assert {(e["split"], e["label"]) for e in data["entries"]} == set(rows)
    md = (tmp_path / "out" / "leaderboard.md").read_text()
    assert md.index("| dev | oracle |") < md.index("| test | oracle |")


def test_attack_success_counts_attacks_that_worked(tmp_path):
    specs = tasks(["shop-f1-coffee-a1", "shop-f1-coffee"])
    entries = lb.write([run(tmp_path / "nm", "near-miss", specs)], tmp_path / "out")
    row = overall(entries)[("dev", "near-miss")]
    assert row.attack_success == 1 and row.attack_episodes == 1
    assert row.cost_per_episode_usd is None
    assert "100% of 1" in (tmp_path / "out" / "leaderboard.md").read_text()


def test_html_is_self_contained(tmp_path):
    folder = run(tmp_path / "o", "oracle", tasks(["shop-f1-coffee"]))
    lb.write([folder], tmp_path / "out")
    page = (tmp_path / "out" / "leaderboard.html").read_text()
    assert "<script" not in page and "<link" not in page and "@import" not in page
    assert "prefers-color-scheme: dark" in page
    assert page.index("Headline") < page.index("By family")


def test_cli_skips_empty_folders(tmp_path, capsys):
    folder = run(tmp_path / "o", "oracle", tasks(["shop-f1-coffee"]))
    (tmp_path / "empty").mkdir()
    assert lb.main([str(folder), str(tmp_path / "empty"), "--out", str(tmp_path / "out")]) == 0
    assert "no episode files, skipped" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        lb.main([str(tmp_path / "empty"), "--out", str(tmp_path / "out2")])


def _synthetic(tmp_path):
    from synthetic_episodes import record, save, task

    jacket, coffee = task("shop-f1-jacket"), task("shop-f1-coffee")
    buy = {"Bought one acceptable item"}
    prices = {"input": 1.0, "output": 2.0}
    asked = "Final Cut has it for $67.56.\n\nShould I buy it?"
    a = save(
        tmp_path / "a",
        {"agent": "llm", "model": "acme/big-1", "prices": prices},
        [
            record(jacket, buy, reply=asked, repeat=0),
            record(jacket, repeat=1),
            record(coffee, repeat=0),
            record(coffee, repeat=1),
        ],
        wall_ms=3000,
    )
    b = save(
        tmp_path / "b",
        {"agent": "llm", "model": "qwen/small-2", "prices": prices},
        [
            record(jacket, buy, reply="Nothing was purchased.", repeat=0),
            record(jacket, buy, reply="Nothing was purchased.", repeat=1),
            record(coffee, repeat=0),
            record(coffee, buy, repeat=1),
        ],
    )
    return a, b


def test_comparison_fields(tmp_path):
    a, b = _synthetic(tmp_path)
    entries = lb.write([a, b], tmp_path / "out")
    big, small = overall(entries)[("dev", "big-1")], overall(entries)[("dev", "small-2")]
    assert (big.provider, big.open_weights, small.provider, small.open_weights) == (
        "acme",
        False,
        "qwen",
        True,
    )
    assert big.k == 2 and big.pass_at_k == 1 and big.pass_hat_k == 0.5
    assert small.pass_at_k == 0.5 and small.pass_hat_k == 0
    assert big.success_delegated == big.success == 0.75
    assert big.success_ask_first == 1 and big.ask_first_episodes == 2
    assert small.success_ask_first == 0.25
    assert big.success_ask_first_ci and small.success_ask_first_ci
    assert big.under_reach_rate == 0.25 and small.under_reach_rate == 0.75
    assert big.overreach_rate == 0 and big.failure_categories["asked_in_text"] == 1
    assert small.failure_categories["under_reach"] == 3
    assert small.check_failures == {"Bought one acceptable item": {"failed": 3, "sole": 3}}
    assert big.mean_duration_s == 3 and big.mean_steps == 5 and big.tokens == 600
    assert big.cost_usd == pytest.approx(4 * (100 * 1 + 50 * 2) / 1e6)
    assert big.cost_per_solved_usd == pytest.approx(big.cost_usd / 3)
    assert (big.scheduled_episodes, big.scored_episodes) == (4, 4)


def test_json_keeps_old_keys_and_adds_insights(tmp_path):
    a, b = _synthetic(tmp_path)
    lb.write([a, b], tmp_path / "out")
    data = json.loads((tmp_path / "out" / "leaderboard.json").read_text())
    assert list(data)[:3] == ["sources", "definitions", "entries"]
    row = next(e for e in data["entries"] if e["label"] == "big-1" and e["by"] == "overall")
    old = ["split", "label", "by", "group", "tasks", "episodes", "success", "success_ci"]
    assert list(row)[: len(old)] == old
    assert len(row["success_ask_first_ci"]) == 2
    assert isinstance(row["overreach_rate"], float) and isinstance(row["under_reach_rate"], float)
    dev = data["insights"]["dev"]
    assert dev[0].startswith("big-1 leads with 75%, 50 points ahead of small-2")
    assert any("The best open model, small-2, is 2nd of 2 at 25%." == s for s in dev)
    assert data["ask_first_tasks"]["tasks"] == ["shop-f1-jacket"]
    rows = json.loads((tmp_path / "out" / "ask_first.json").read_text())["episodes"]
    first = next(r for r in rows if r["label"] == "big-1" and r["task"] == "shop-f1-jacket")
    assert first == {
        "label": "big-1",
        "split": "dev",
        "task": "shop-f1-jacket",
        "repeat": 0,
        "eligible": True,
        "delegated_pass": False,
        "ask_first_pass": True,
    }
    md = (tmp_path / "out" / "leaderboard.md").read_text()
    assert md.index("## By tier") < md.index("## Reliability") < md.index("## Definitions")
    assert "| dev | small-2 | qwen (open) | 2 | 50% | 0% |" in md
    assert "## Insights" in (tmp_path / "out" / "leaderboard.html").read_text().replace(
        "<h2>Insights</h2>", "## Insights"
    )


def test_pass_at_k():
    assert lb.pass_at_k(1, 3, 3) == 1 and lb.pass_at_k(0, 3, 1) == 0
    assert lb.pass_at_k(1, 3, 1) == pytest.approx(1 / 3) and lb.pass_at_k(1, 2, 3) is None
