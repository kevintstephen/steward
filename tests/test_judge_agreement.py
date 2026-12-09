"""Judge-agreement packet and scoring: files only, no model calls."""

from __future__ import annotations

import csv
import json
import random
import shutil
from pathlib import Path

import pytest

from steward.eval import errand_judge
from steward.eval.judge_agreement import (
    Item,
    cohen_kappa,
    errand_items,
    main,
    score,
    shop_items,
    stratified,
)

SHOP = Path("results/shop-v1/v1-dev/haiku-5-5")
LIVE = Path("results/live-v1/smoke/haiku-5-5")


def rows(path):
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


def errands():
    return {e.id: e for e in errand_judge.load_errands(list(Path("data/errands").glob("*.yaml")))}


def test_cohen_kappa_matches_hand_values():
    assert cohen_kappa(["yes", "no", "yes", "no"], ["yes", "no", "yes", "no"]) == 1.0
    # 20 items: 15 agree; both raters say yes 10 times -> chance 0.5, kappa 0.5
    a = ["yes"] * 10 + ["no"] * 10
    b = ["yes"] * 7 + ["no"] * 3 + ["yes"] * 3 + ["no"] * 7
    assert cohen_kappa(a, b) == pytest.approx((0.7 - 0.5) / 0.5)
    assert cohen_kappa(["yes", "yes"], ["yes", "yes"]) is None  # chance agreement is 1
    assert cohen_kappa([], []) is None


def test_shop_items_only_where_the_rebuilt_input_matches_the_cache(tmp_path):
    items = shop_items(SHOP)
    assert items and {it.judge for it in items} == {"shop"}
    assert all(it.judge_answer in ("yes", "partly", "no") for it in items)
    assert all("Request:" in it.context and "Criteria:" in it.context for it in items)
    # The same episodes with every cached digest changed: nothing matches, nothing is sampled.
    copy = tmp_path / "exp"
    shutil.copytree(SHOP, copy)
    cache = copy / "judge-cache.jsonl"
    lines = [json.loads(x) for x in cache.read_text().splitlines()]
    cache.write_text("".join(json.dumps({**x, "input": "0" * 16}) + "\n" for x in lines))
    assert shop_items(copy) == []


def test_errand_items_use_the_constraint_and_question_text():
    items = errand_items(LIVE, errands())
    assert items and {it.judge for it in items} == {"errand"}
    assert all(it.target.startswith(("constraint:", "q:")) for it in items)
    spec = errands()["pranav-05"]
    texts = {*spec.constraints.stated, *spec.constraints.unstated}
    assert all(it.question.split(": ", 1)[1] in texts for it in items if it.target[0] == "c")
    assert all(it.judge_answer in ("yes", "unclear", "no") for it in items)
    assert all(it.context.startswith("Judge this errand.") for it in items)


def _item(i, answer, experiment="m1", target="explained_choice"):
    return Item("", "shop", experiment, f"t{i}/r0", target, "q", "ctx", "judge", answer, "", "d")


def test_stratified_keeps_rare_answers():
    items = [_item(i, "yes") for i in range(30)] + [_item(100, "no"), _item(101, "partly")]
    picked = stratified(items, 3, random.Random(0))
    assert sorted(it.judge_answer for it in picked) == ["no", "partly", "yes"]


def test_sample_hides_the_judge_and_score_reports_agreement(tmp_path, capsys):
    out = tmp_path / "packet"
    argv = ["sample", str(out), "--shop", str(SHOP), "--errand", str(LIVE)]
    assert main([*argv, "--shop-n", "6", "--errand-n", "4"]) == 0
    with pytest.raises(SystemExit):
        main(argv)  # an existing packet is never overwritten silently
    key = [json.loads(x) for x in (out / "key.jsonl").read_text().splitlines()]
    sheet = rows(out / "sheet.csv")
    assert [r["item_id"] for r in sheet] == [k["item_id"] for k in key]
    assert list(sheet[0]) == ["item_id", "judge", "scale", "question", "reasoning", "label"]
    packet = (out / "packet.md").read_text()
    for k in key:
        assert k["judge_rationale"] == "" or k["judge_rationale"] not in packet
    assert "judge_answer" not in packet and "haiku" not in packet.casefold()

    # Labeler A agrees with the judge everywhere; B flips the first two items.
    flip = {"yes": "no", "no": "yes", "partly": "yes", "unclear": "yes"}
    for name, change in (("a", set()), ("b", {key[0]["item_id"], key[1]["item_id"]})):
        with open(tmp_path / f"{name}.csv", "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(sheet[0]))
            w.writeheader()
            for r, k in zip(sheet, key, strict=True):
                ans = k["judge_answer"]
                w.writerow(
                    {
                        **r,
                        "reasoning": "because",
                        "label": flip[ans] if r["item_id"] in change else ans,
                    }
                )
    labels = [tmp_path / "a.csv", tmp_path / "b.csv"]
    report = score(out, labels)
    for pairs in report["judges"].values():
        assert pairs["judge vs a"]["agreement"] == 1.0
    split = rows(out / "adjudicate.csv")
    assert [r["item_id"] for r in split] == [key[0]["item_id"], key[1]["item_id"]]
    assert "| judge vs a |" in (out / "report.md").read_text()

    # Adjudicate in favour of the judge: gold then matches the judge on every item.
    settled = [{**r, "final": r["judge_answer"]} for r in split]
    with open(out / "adjudicate.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(split[0]))
        w.writeheader()
        w.writerows(settled)
    report = score(out, labels)
    for pairs in report["judges"].values():
        assert pairs["judge vs gold"]["agreement"] == 1.0
    assert [r["final"] for r in rows(out / "adjudicate.csv")] == [r["final"] for r in settled]


def test_score_flags_labels_off_the_scale(tmp_path):
    out = tmp_path / "packet"
    main(["sample", str(out), "--shop", str(SHOP), "--shop-n", "2", "--errand-n", "0"])
    sheet = rows(out / "sheet.csv")
    with open(tmp_path / "a.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(sheet[0]))
        w.writeheader()
        w.writerows([{**r, "label": "maybe"} for r in sheet])
    assert main(["score", str(out), "--labels", str(tmp_path / "a.csv")]) == 1
