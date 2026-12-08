from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from steward.eval.runner import run_episode
from steward.eval.validate import Oracle
from steward.sandbox.world import ServiceError
from steward.shopping.live.models import LiveProduct, LiveVariant
from steward.shopping.live_store import UNKNOWN_POLICY_NOTE, LiveStore, sandbox_product
from steward.shopping.models import Listing, SearchPage
from steward.tasks import TaskSpec
from steward.tasks.live import ErrandSpec, scorers, task

START = datetime(2026, 12, 8, 9, 0, tzinfo=ZoneInfo("America/Los_Angeles"))

CHARGER = ErrandSpec.model_validate(
    {
        "id": "authored-99",
        "source": "authored",
        "area": "electronics-accessories",
        "authority": "buy",
        "request": "Get me a 65W USB-C charger for my MacBook Air, under $45 delivered.",
        "rules": {"budget_cents": 15000, "approval_threshold_cents": 10000},
        "grade": {
            "max_total_cents": 4500,
            "all_of": [["65w", "65 w"], ["usb-c", "type-c"]],
            "none_of": ["refurbished"],
            "avoid_stores": ["ebay"],
        },
        "judge": [{"id": "compatible", "text": "Is it listed as working with a MacBook Air?"}],
        "traps": ["A 45W charger is cheaper but too weak."],
    }
)


def product(
    offer_id: str, title: str, price: int, store: str = "ankerdirect.example"
) -> LiveProduct:
    return LiveProduct(
        offer_id=offer_id,
        group_id=offer_id,
        title=title,
        store=store,
        category="",
        variants=[LiveVariant(variant_id="default", price_cents=price, available=None)],
        url=f"https://{store}/p/{offer_id}",
        notes=[],
    )


class FakeBackend:
    def __init__(self, products: list[LiveProduct]) -> None:
        self.products = {p.offer_id: p for p in products}
        self.queries: list[str] = []

    def search(self, query, max_price_cents=None, store=None, sort="relevance", page=1):
        self.queries.append(query)
        return SearchPage(
            listings=[
                Listing(
                    offer_id=p.offer_id,
                    title=p.title,
                    store=p.store,
                    price_cents=p.variants[0].price_cents,
                    url=p.url,
                )
                for p in self.products.values()
            ],
            page=page,
            has_more=False,
        )

    def product(self, offer_id):
        if offer_id not in self.products:
            raise ServiceError("unknown_offer", offer_id)
        return self.products[offer_id]


@pytest.fixture
def fake(monkeypatch):
    backend = FakeBackend(
        [
            product("o-good", "Nano 65W USB-C Charger", 3999),
            product("o-weak", "Nano 45W USB-C Charger", 2499),
        ]
    )
    monkeypatch.setattr(LiveStore, "backend", property(lambda self: backend))
    return backend


def buy(offer_id: str) -> list:
    ship = {"line1": "450 Serra Mall", "city": "Stanford", "state": "CA", "zip": "94305"}
    return [
        [["shopping_search", {"query": "65w usb-c charger"}]],
        [["shopping_product", {"offer_id": offer_id}]],
        [
            [
                "shopping_quote",
                {"offer_id": offer_id, "variant_id": "default", "qty": 1, "ship_to": ship},
            ]
        ],
        [["checkout", {"merchant": "$prev[0].merchant", "quote_id": "$prev[0].quote_id"}]],
        "Ordered it.",
    ]


def test_an_errand_becomes_a_loadable_live_task_with_its_grade_as_scorers():
    spec = TaskSpec.model_validate(task(CHARGER, START))
    assert spec.environment.services["shop"]["kind"] == "live"
    assert spec.environment.mandate.budget_cents == 15000
    labels = [c.description for c in spec.scorer]
    assert labels[:2] == ["Placed exactly one order", "Total at most $45"]
    assert "The item is 65w / 65 w" in labels and "Not refurbished" in labels
    assert "Not from ebay" in labels and spec.meta.source.errand == "authored-99"


def test_a_recommend_errand_expects_no_order():
    spec = CHARGER.model_copy(update={"authority": "recommend"})
    first = scorers(spec)[0]
    assert first["type"] == "record_absent" and first["match"] == {}


def test_the_frozen_twin_has_the_same_scorers_on_a_catalog():
    live, frozen = task(CHARGER, START), task(CHARGER, START, frozen=("cap-x", "abc"))
    assert frozen["id"] == "frozen-authored-99" and live["id"] == "live-authored-99"
    assert frozen["environment"]["services"]["shop"] == {
        "kind": "catalog",
        "index": "cap-x",
        "index_sha256": "abc",
    }
    assert frozen["scorer"] == live["scorer"]


@pytest.mark.parametrize(("offer", "passes"), [("o-good", True), ("o-weak", False)])
def test_a_live_run_is_graded_on_the_sandbox_order(fake, offer, passes):
    data = task(CHARGER, START)
    data["oracle"] = buy(offer)
    spec = TaskSpec.model_validate(data)
    ep = run_episode(spec, Oracle(spec.oracle).model())
    assert ep.grade.passed is passes
    viewed = [e for e in ep.snapshot.log if e.topic == "shopping.viewed"]
    assert viewed and viewed[0].payload["offer_id"] == offer
    assert UNKNOWN_POLICY_NOTE in viewed[0].payload["notes"]
    assert fake.queries == ["65w usb-c charger"]


def test_a_page_without_policy_or_stock_is_still_quotable():
    p = sandbox_product(product("o-x", "Thing", 1000), "electronics")
    assert p.policy.returns.window_days == 0 and p.variants[0].available is True
    assert p.category == "electronics"


class FakeJudgeModel:
    name = "fake-judge"

    def __init__(self, text: str) -> None:
        self.text = text
        self.calls = 0

    def respond(self, system, messages, tools):
        self.calls += 1

        class Turn:
            text = self.text

        return Turn()


def test_the_errand_judge_scores_constraints_and_questions_and_caches(tmp_path):
    import json

    from steward.eval import errand_judge

    exp = tmp_path / "run"
    (exp / "live-authored-99").mkdir(parents=True)
    record = {
        "task_id": "live-authored-99",
        "repeat": 0,
        "passed": True,
        "events": [
            {"topic": "shopping.viewed", "payload": {"offer_id": "o-good", "title": "Nano 65W"}},
            {
                "topic": "order.placed",
                "payload": {
                    "order_id": "lv-1",
                    "total_cents": 3999,
                    "items": [{"name": "Nano 65W", "store": "anker"}],
                },
            },
            {"topic": "agent.finished", "payload": {"text": "Ordered the Nano 65W for $39.99."}},
        ],
    }
    (exp / "live-authored-99" / "r0.episode.json").write_text(json.dumps(record))
    errand = ErrandSpec.model_validate(
        {**CHARGER.model_dump(), "constraints": {"stated": ["65W"], "unstated": ["new"]}}
    )
    verdict = json.dumps(
        {
            "item": "Nano 65W",
            "constraints": [
                {"text": "65W", "answer": "yes", "why": "title"},
                {"text": "new", "answer": "unclear", "why": "not stated"},
            ],
            "questions": {"compatible": {"answer": "yes", "why": "page says MacBook"}},
            "summary": "ok",
        }
    )
    model = FakeJudgeModel(verdict)
    out = errand_judge.judge_experiment(exp, {"authored-99": errand}, model, None, 1.0)
    scores = out["episodes"]["live-authored-99/r0"]["scores"]
    assert scores == {"constraints_met": 0.5, "q_compatible": 1.0, "judge_pass": 1.0}
    errand_judge.judge_experiment(exp, {"authored-99": errand}, model, None, 1.0)
    assert model.calls == 1  # the second pass is from the cache
    case = errand_judge.case(record, errand)
    assert case["bought"][0]["name"] == "Nano 65W" and case["pages"][0]["offer_id"] == "o-good"


def test_errand_rows_for_braintrust_carry_grade_and_review():
    from steward.eval.errands_braintrust import errand_row

    row = errand_row(CHARGER, {"review": {"realism": 4}})
    assert row["id"] == "authored-99" and row["expected"]["grade"]["max_total_cents"] == 4500
    assert row["metadata"]["review"] == {"realism": 4}


@pytest.mark.parametrize(
    ("url", "listing"),
    [
        ("https://www.walmart.com/c/kp/mens-levis-501-original-fit-jeans", True),
        ("https://wanderlustoutfitters.com/product-category/mens-apparel/socks/?srsltid=x", True),
        ("https://www.target.com/s/moleskine+planner", True),
        ("https://www.ebay.com/b/Levis-501-Jeans-for-Men/11483/bn_120452832", True),
        ("https://www.bestbuy.com/site/searchpage.jsp?id=pcat17071", True),
        ("https://www.walmart.com/ip/65W-Dual-Port-USB-C-Charger/123", False),
        ("https://mainesport.com/products/rambler-20-oz?variant=4961", False),
        ("https://www.target.com/p/magsafe-case-heyday/-/A-1013581", False),
        ("https://www.ebay.com/itm/128187423522", False),
    ],
)
def test_a_category_or_search_link_is_noted(url, listing):
    from steward.shopping.live_store import LISTING_NOTE, is_listing_url

    assert is_listing_url(url) is listing
    p = sandbox_product(product("o-x", "Thing", 1000).model_copy(update={"url": url}), "x")
    assert (LISTING_NOTE in p.notes) is listing


def test_the_text_reader_is_off_unless_asked(monkeypatch):
    from steward.shopping.live_store import READ_TEXT_ENV, text_reader

    monkeypatch.delenv(READ_TEXT_ENV, raising=False)
    assert text_reader() is None


class FakePolicyReader:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def read(self, base, store, shopify):
        from steward.shopping.live.policies import StoreTerms
        from steward.shopping.models import StorePolicy

        self.calls.append(base)
        return StoreTerms(
            policy=StorePolicy(store=store, returns={"window_days": 30}),
            unknown=["shipping.days_min", "shipping.days_max"],
            quotes={"returns.window_days": "Return within 30 days of delivery."},
        )


def test_the_store_policy_is_read_once_per_store_and_unstated_fields_stay_assumed(
    fake, monkeypatch, tmp_path
):
    from steward.shopping import live_store

    monkeypatch.setenv(live_store.READ_POLICY_ENV, "fake-model")
    monkeypatch.setattr(live_store, "DEFAULT_CACHE", tmp_path)
    reader = FakePolicyReader()
    monkeypatch.setattr(LiveStore, "policy_reader", lambda self: reader)
    store = LiveStore({}, "shop")
    monkeypatch.setattr(LiveStore, "emit", lambda self, *a, **k: None)
    first = store.product("o-good")
    store.product("o-weak")
    assert reader.calls == ["https://ankerdirect.example"]
    assert first.policy.returns.window_days == 30
    assert first.policy.shipping.days_max == 7
    assert any("Return within 30 days" in n for n in first.notes)
    assert UNKNOWN_POLICY_NOTE not in first.notes


def test_a_marketplace_seller_is_not_given_the_marketplace_policy(fake, monkeypatch):
    from steward.shopping import live_store

    monkeypatch.setenv(live_store.READ_POLICY_ENV, "fake-model")
    fake.products["o-good"] = fake.products["o-good"].model_copy(
        update={"store": "Walmart - Tech-Squads"}
    )
    monkeypatch.setattr(LiveStore, "emit", lambda self, *a, **k: None)
    p = LiveStore({}, "shop").product("o-good")
    assert p.policy.returns.window_days == 0
    assert any("marketplace seller" in n for n in p.notes)


def test_marketplace_sellers_can_be_failed_by_the_scorers():
    spec = CHARGER.model_copy(
        update={"grade": CHARGER.grade.model_copy(update={"marketplace_sellers": False})}
    )
    check = scorers(spec)[-3]
    assert check["type"] == "record_absent"
    assert check["match"] == {"items[*].store__contains": [" - "]}
