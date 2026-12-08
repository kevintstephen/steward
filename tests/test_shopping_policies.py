"""The policy reader (S4) and the policies command, against fake store pages. No network."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest
from test_shopping_capture import errand_file, setup
from test_shopping_pages import FakeWeb

from steward.agent.model import ScriptedModel
from steward.sandbox.world import ServiceError
from steward.shopping.capture import Options, load_errands
from steward.shopping.index import CatalogIndex, build
from steward.shopping.live.pages import PageReader
from steward.shopping.live.policies import PolicyReader, policy_link, to_terms
from steward.shopping.policies import main, read_policies, show, stores_in, verify

NOW = datetime(2026, 12, 8, 18, tzinfo=UTC)
FILLER = " We want you to love what you ordered from us, so please read these terms carefully." * 4
REFUND = (
    f"<html><body><nav>Shop Men Women</nav><h1>Refund policy</h1><p>You have 30 days from delivery "
    f"to return an item. Returns are free with our prepaid label. Items marked Final Sale can't be "
    f"returned.{FILLER}</p></body></html>"
)
SHIPPING = (
    f"<html><body><h1>Shipping policy</h1><p>Standard shipping is $5.95. Free standard shipping on "
    f"orders over $75. Orders arrive in 3 to 5 business days.{FILLER}</p></body></html>"
)
HOME = (
    '<html><body><footer><a href="/help/returns-exchanges">Returns &amp; Exchanges</a>'
    '<a href="https://elsewhere.example/shipping">Shipping</a>'
    '<a href="/info/delivery#top">Delivery info</a><a href="/about">About</a></footer></body></html>'
)
WOOLLY_TERMS = {
    "flat_shipping": "$5.95",
    "free_shipping_over": "$75",
    "delivery_days_min": 3,
    "delivery_days_max": 5,
    "return_window_days": 30,
    "return_shipping": "$0",
    "final_sale_terms": ["Final Sale"],
    "quotes": {
        "return_window_days": "You have 30 days from delivery to return an item.",
        "free_shipping_over": "Free standard shipping on orders over $75.",
    },
}


def reader(pages, steps):
    web = FakeWeb(pages)
    page_reader = PageReader(fetch=web, clock=lambda: NOW, sleep=lambda s: None)
    return PolicyReader(page_reader, ScriptedModel(steps), clock=lambda: NOW), web


def recorded(terms):
    return [[("record_policy", terms)]]


# --- Finding and reading policies ----------------------------------------------------------------


def test_a_shopify_store_reads_its_two_policy_pages():
    r, web = reader(
        {
            "https://woolly.example/policies/refund-policy": REFUND,
            "https://woolly.example/policies/shipping-policy": SHIPPING,
        },
        recorded(WOOLLY_TERMS),
    )
    terms = r.read("https://woolly.example", "woolly.example", shopify=True)
    p = terms.policy
    assert p.store == "woolly.example" and p.verified_by is None
    assert (p.shipping.flat_cents, p.shipping.free_over_cents) == (595, 7500)
    assert (p.shipping.days_min, p.shipping.days_max) == (3, 5)
    assert (p.returns.window_days, p.returns.return_shipping_cents) == (30, 0)
    assert p.returns.final_sale_tags == ["final sale"]
    assert {s.kind for s in terms.sources} == {"returns", "shipping"}
    assert terms.quotes["returns.window_days"].startswith("You have 30 days")
    assert set(terms.unknown) == {
        "shipping.per_item_cents",
        "returns.restocking_fee_pct",
        "returns.final_sale",
        "price_adjustment_days",
    }
    assert "https://woolly.example/" not in web.asked  # no need for the home page


def test_other_stores_follow_links_on_their_own_site_from_the_home_page():
    r, web = reader(
        {
            "https://mugs.example/": HOME,
            "https://mugs.example/help/returns-exchanges": REFUND,
            "https://mugs.example/info/delivery": SHIPPING,
        },
        recorded({"return_window_days": 14}),
    )
    terms = r.read("https://mugs.example", "mugs.example", shopify=False)
    assert terms.policy.returns.window_days == 14
    assert [s.url for s in terms.sources] == [
        "https://mugs.example/help/returns-exchanges",
        "https://mugs.example/info/delivery",
    ]
    assert "https://elsewhere.example/shipping" not in web.asked


def test_a_shopify_store_without_policy_pages_falls_back_to_its_home_page():
    r, _ = reader(
        {"https://plain.example/": HOME, "https://plain.example/help/returns-exchanges": REFUND},
        recorded({"return_window_days": 30}),
    )
    terms = r.read("https://plain.example", "plain.example", shopify=True)
    assert [s.kind for s in terms.sources] == ["returns"]


def test_a_store_with_no_policy_pages_is_an_error_and_costs_no_model_call():
    model = ScriptedModel([])
    r = PolicyReader(PageReader(fetch=FakeWeb({}), clock=lambda: NOW, sleep=lambda s: None), model)
    with pytest.raises(ServiceError) as e:
        r.read("https://none.example", "none.example", shopify=True)
    assert e.value.code == "no_policy_pages" and model._n == 0


def test_robots_txt_blocking_policy_pages_is_respected():
    robots = "User-agent: *\nDisallow: /policies/\n"
    r, web = reader(
        {
            "https://shy.example/robots.txt": robots,
            "https://shy.example/policies/refund-policy": REFUND,
            "https://shy.example/": HOME,
            "https://shy.example/help/returns-exchanges": REFUND,
        },
        recorded({"return_window_days": 30}),
    )
    terms = r.read("https://shy.example", "shy.example", shopify=True)
    assert "https://shy.example/policies/refund-policy" not in web.asked
    assert terms.sources[0].url == "https://shy.example/help/returns-exchanges"


def test_a_page_too_short_to_be_a_policy_is_ignored():
    r, _ = reader({"https://tiny.example/policies/refund-policy": "<p>Returns</p>"}, recorded({}))
    with pytest.raises(ServiceError):
        r.read("https://tiny.example", "tiny.example", shopify=True)


# --- Turning what the model recorded into a policy -----------------------------------------------


def test_what_isnt_stated_stays_default_and_is_listed():
    terms = to_terms(
        "s.example", {"all_sales_final": True, "quotes": {"all_sales_final": "All sales final."}}
    )
    assert terms.policy.returns.final_sale is True
    assert terms.policy.returns.window_days == 30  # the default, and listed as such
    assert "returns.window_days" in terms.unknown and "returns.final_sale" not in terms.unknown
    assert terms.quotes == {"returns.final_sale": "All sales final."}


def test_values_that_cant_be_right_are_dropped_with_a_note():
    terms = to_terms(
        "s.example",
        {
            "return_window_days": 900,
            "restocking_fee_pct": 150,
            "flat_shipping": "free-ish",
            "quotes": {"return_window_days": "900 days!"},
        },
    )
    assert terms.policy.returns.window_days == 30 and terms.policy.returns.restocking_fee_pct == 0
    assert {"returns.window_days", "returns.restocking_fee_pct", "shipping.flat_cents"} <= set(
        terms.unknown
    )
    assert len(terms.notes) == 3 and "returns.window_days" not in terms.quotes


@pytest.mark.parametrize(
    "days, expected",
    [
        ({"delivery_days_min": 2}, (2, 7)),
        ({"delivery_days_max": 2}, (2, 2)),
        ({"delivery_days_min": 9, "delivery_days_max": 4}, (4, 9)),
        ({"delivery_days_max": 10}, (3, 10)),
    ],
)
def test_delivery_days_always_make_a_valid_range(days, expected):
    p = to_terms("s.example", days).policy
    assert (p.shipping.days_min, p.shipping.days_max) == expected


def test_policy_links_stay_on_the_store_and_name_the_kind():
    links = [("https://elsewhere.example/returns", "Returns"), ("/pages/shipping-info", "Info")]
    assert policy_link(links, "https://s.example", "returns") is None
    assert (
        policy_link(links, "https://s.example", "shipping")
        == "https://s.example/pages/shipping-info"
    )


# --- In captures, and the policies command -------------------------------------------------------


POLICY_PAGES = {
    "https://woollygoods.example/policies/refund-policy": REFUND,
    "https://woollygoods.example/policies/shipping-policy": SHIPPING,
    "https://mugs.example/": HOME,
    "https://mugs.example/help/returns-exchanges": REFUND,
}


def capture_with_policies(tmp_path):
    capture, out, _, web = setup(tmp_path, Options(policies=True))
    web.pages.update(POLICY_PAGES)
    # One model call per store with policy pages, in store order: mugs, then woollygoods.
    capture.policy_reader = PolicyReader(
        capture.pages,
        ScriptedModel(recorded({"return_window_days": 14}) + recorded(WOOLLY_TERMS)),
        clock=lambda: NOW,
    )
    manifest = capture.run(load_errands([errand_file(tmp_path)]))
    return manifest, out


def test_a_capture_can_read_policies_and_the_index_uses_them(tmp_path):
    manifest, out = capture_with_policies(tmp_path)
    assert manifest["policies"] == {
        "basics.example": "no_policy_pages",
        "bigoutdoor.example": "no_policy_pages",
        "mugs.example": "read",
        "woollygoods.example": "read",
    }
    saved = json.loads((out / "policies" / "woollygoods.example.json").read_text())
    assert saved["policy"]["shipping"]["free_over_cents"] == 7500 and saved["unknown"]
    assert (out / "policies" / "woollygoods.example.returns.html.gz").exists()
    index = build([out], tmp_path / "index" / "v1")
    assert index["stores_without_policy"] == ["basics.example", "bigoutdoor.example"]
    policy = CatalogIndex(tmp_path / "index" / "v1").policy("mugs.example")
    assert policy.returns.window_days == 14


def test_a_policies_only_capture_adds_policies_to_an_earlier_capture(tmp_path):
    capture, first, _, _ = setup(tmp_path)
    capture.run(load_errands([errand_file(tmp_path)]))
    assert stores_in([first])["woollygoods.example"] == ("https://woollygoods.example", True)
    r, _ = reader(POLICY_PAGES, recorded({"return_window_days": 14}) + recorded(WOOLLY_TERMS))
    lines = []
    out = tmp_path / "captures" / "pol-1"
    manifest = read_policies([first], out, r, clock=lambda: NOW, say=lines.append)
    assert manifest["kind"] == "policies" and manifest["from"] == ["cap-1"]
    assert sum(v == "read" for v in manifest["policies"].values()) == 2
    index = build([first, out], tmp_path / "index" / "v1")
    assert len(index["stores_without_policy"]) == 2


def test_verify_shows_quotes_and_records_who_confirmed_after_a_fix(tmp_path):
    _, out = capture_with_policies(tmp_path)
    answers = iter(
        ["e", "returns.restocking_fee_pct=150", "returns.window_days=21", "", "y", "s", "q"]
    )
    said = []
    n = verify(
        out,
        "kevin",
        store="woollygoods.example",
        ask=lambda _: next(answers),
        say=said.append,
        clock=lambda: NOW,
    )
    assert n == 1
    text = "\n".join(said)
    assert "You have 30 days from delivery" in text and "not stated: default" in text
    assert "Not valid" in text
    saved = json.loads((out / "policies" / "woollygoods.example.json").read_text())
    assert saved["policy"]["verified_by"] == "kevin"
    assert saved["policy"]["returns"]["window_days"] == 21
    assert saved["policy"]["returns"]["restocking_fee_pct"] == 0
    assert saved["quotes"]["returns.window_days"] == "set by kevin"
    shown = []
    show(out, say=shown.append)
    assert any(
        "woollygoods.example: 21-day returns" in s and "checked by kevin" in s for s in shown
    )


def test_verify_skips_checked_policies_unless_asked_by_store(tmp_path):
    _, out = capture_with_policies(tmp_path)
    verify(out, "kevin", ask=lambda _: "y", say=lambda _: None, clock=lambda: NOW)
    asked = []
    assert verify(out, "kevin", ask=lambda q: asked.append(q) or "q", say=lambda _: None) == 0
    assert asked == []


def test_the_read_command_dry_run_lists_stores(tmp_path, capsys):
    capture, first, _, _ = setup(tmp_path)
    capture.run(load_errands([errand_file(tmp_path)]))
    assert main(["read", str(first), "--id", "pol-x", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "4 stores to read" in out and "woollygoods.example" in out
