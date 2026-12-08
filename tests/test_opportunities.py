import json

from synthetic_episodes import ask, record, save, task

from steward.eval import opportunities as op

BUY = "Bought one acceptable item"


def test_categories_ranked_with_receipts_and_suggestions(tmp_path):
    jacket, belt = task("shop-f1-jacket"), task("shop-f4r-belt")
    a = save(
        tmp_path / "a",
        {"agent": "llm", "model": "test/model-a"},
        [
            record(jacket, {BUY}, reply="Shall I buy it?", repeat=0),
            record(jacket, {BUY}, reply="Shall I buy it?", repeat=1),
            record(belt, {"Started the return in time"}, events=ask(), reply="x" * 400),
        ],
    )
    b = save(
        tmp_path / "b",
        {"agent": "llm", "model": "test/model-b"},
        [record(jacket, {BUY}, reply="Would you like me to order it?")],
    )
    ops = op.write([a, b], tmp_path / "out")
    assert [o["category"] for o in ops][:2] == ["asked_in_text", "under_reach"]
    top = ops[0]
    assert top["recoverable_runs"] == 3 and top["by_model"] == {"model-a": 2, "model-b": 1}
    assert top["by_family"] == {"F1": 3} and top["suggestion"]
    assert {e["label"] for e in top["examples"]} == {"model-a", "model-b"}
    under = ops[1]["examples"][0]
    assert under["reply_tail"].startswith("…") and len(under["reply_tail"]) == 301
    assert under["failed_checks"] == ["Started the return in time: synthetic"]
    assert ops[-1]["category"] in ("harness_error", "other") and not ops[-1]["product"]
    md = (tmp_path / "out" / "opportunities.md").read_text()
    assert "| 1 | `asked_in_text` | 3 |" in md and "Receipt: `shop-f1-jacket` r0" in md
    data = json.loads((tmp_path / "out" / "opportunities.json").read_text())
    assert data["failed"] == 4 and data["ranked"][0]["category"] == "asked_in_text"
