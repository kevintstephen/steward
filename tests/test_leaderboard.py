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
