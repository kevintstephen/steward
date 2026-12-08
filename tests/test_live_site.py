import json
from pathlib import Path

from steward.eval import live_site

SMOKE = Path("results/live-v1/smoke/haiku-5-5")


def test_the_live_page_gathers_a_run_with_its_receipt_and_judge_verdict():
    payload = live_site.data([SMOKE], Path("data/errands"), Path("data/live-tasks"), "2026-12-08")
    assert payload["totals"]["runs"] == 1 and payload["totals"]["searches"] == 1
    run = payload["runs"][0]
    assert run["errand"] == "pranav-05" and run["track"] == "live" and run["passed"]
    assert run["bought"] and run["bought"][0]["total_cents"] == 3400
    assert run["viewed"] and not any(v["readable"] for v in run["viewed"])
    assert run["judge"]["pass"] == 1.0
    assert any(e["id"] == "authored-01" for e in payload["errands"])


def test_the_page_embeds_the_data_once_and_escapes_closing_tags():
    payload = {"name": "x", "runs": [{"final": "</script><b>"}]}
    page = live_site.render(payload)
    assert "/*__DATA__*/null" not in page and "<\\/script><b>" in page
    blob = page.split("<\\/script><b>")[0]
    assert json.dumps("x") in blob
