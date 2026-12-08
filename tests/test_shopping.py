from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from steward.agent import ScriptedModel
from steward.commerce.payment import PaymentToken
from steward.eval.runner import run_episode
from steward.sandbox import ServiceError, World
from steward.sandbox.registry import SERVICES
from steward.shopping import Quote, ShoppingBackend, shopping_tools
from steward.tasks.spec import TaskSpec
from steward.testing.contracts import check_order_store
from steward.testing.fake_shopping import FakeShoppingStore
from steward.tools import Toolbox

T0 = datetime(2026, 12, 1, 17, tzinfo=UTC)
HOME = {"line1": "450 Serra Mall", "city": "Stanford", "state": "CA", "zip": "94305"}


def policy(store, **over):
    return {
        "store": store,
        "shipping": {"flat_cents": 600, "free_over_cents": 7_500, "days_min": 2, "days_max": 5},
        "returns": {"window_days": 30, "final_sale_tags": ["final-sale"]},
        "price_adjustment_days": 14,
        **over,
    }


def product(offer_id, title, price, store="northline.example", **over):
    return {
        "offer_id": offer_id,
        "group_id": over.pop("group_id", offer_id),
        "title": title,
        "brand": "Northline",
        "store": store,
        "category": "clothing",
        "variants": over.pop(
            "variants",
            [
                {"variant_id": "m", "options": {"size": "M"}, "price_cents": price},
                {"variant_id": "l", "options": {"size": "L"}, "price_cents": price},
            ],
        ),
        "url": f"https://{store}/products/{offer_id}",
        "policy": policy(store),
        **over,
    }


CATALOG = [
    product("nl-crew", "Merino Crewneck Sweater", 8_900),
    product("nl-vest", "Merino Sweater Vest", 6_000, tags=["final-sale"]),
    product(
        "ob-crew", "Merino Crewneck Sweater", 7_200, store="oakbay.example", group_id="nl-crew"
    ),
    product(
        "nl-sold",
        "Cashmere Crewneck Sweater",
        19_000,
        variants=[
            {"variant_id": "m", "options": {"size": "M"}, "price_cents": 19_000, "available": False}
        ],
    ),
]


def shop() -> tuple[World, FakeShoppingStore]:
    w = World(T0)
    store = FakeShoppingStore({"products": CATALOG}, name="shop")
    w.register(store)
    return w, store


def token(store, amount, n=1):
    return PaymentToken(
        id=f"tok-{n}", merchant=store.name, max_amount_cents=amount, authorization="rule"
    )


def buy(w, store, offer_id="nl-crew", variant_id="m", qty=1):
    q = store.quote(offer_id, variant_id, qty, HOME)
    return store.checkout(q.quote_id, token(store, q.total_cents, n=len(store.state.orders) + 1))


# --- Data model ----------------------------------------------------------------------------


def test_a_quote_must_add_up():
    with pytest.raises(ValidationError, match="sum of its parts"):
        Quote(
            merchant="shop",
            quote_id="q-1",
            lines=[{"description": "x", "amount_cents": 100, "category": "clothing"}],
            subtotal_cents=100,
            shipping_cents=50,
            tax_cents=0,
            fees_cents=0,
            total_cents=100,
            expires_at=T0,
            delivers_by=T0,
        )


# --- Tools ---------------------------------------------------------------------------------


def test_the_fake_is_a_shopping_backend_and_its_tools_register():
    _, store = shop()
    assert isinstance(store, ShoppingBackend)
    names = list(Toolbox(shopping_tools(store)).tools)
    assert names == [
        "shopping_search",
        "shopping_product",
        "shopping_quote",
        "shopping_orders",
        "shopping_cancel",
        "shopping_return",
        "shopping_price_adjustment",
        "shopping_update_address",
    ]
    live = [t.name for t in shopping_tools(store, post_purchase=False)]
    assert live == names[:4]


def test_a_service_error_reaches_the_agent_as_an_error_result():
    _, store = shop()
    out = Toolbox(shopping_tools(store)).call("shopping_search", {"query": "parka"})
    assert out.is_error and out.content.startswith("no_results")


# --- Search --------------------------------------------------------------------------------


def test_search_matches_every_keyword_and_filters():
    _, store = shop()
    assert [x.offer_id for x in store.search("merino crewneck").listings] == ["nl-crew", "ob-crew"]
    assert [x.offer_id for x in store.search("merino", max_price_cents=7_000).listings] == [
        "nl-vest"
    ]
    assert [x.offer_id for x in store.search("crewneck", store="oakbay.example").listings] == [
        "ob-crew"
    ]
    by_price = store.search("sweater", sort="price").listings
    assert [x.price_cents for x in by_price] == sorted(x.price_cents for x in by_price)


def test_search_pages_ten_at_a_time():
    w = World(T0)
    many = [product(f"tee-{i:02}", f"Cotton Tee {i}", 2_000 + i) for i in range(23)]
    store = FakeShoppingStore({"products": many}, name="shop")
    w.register(store)
    first, third = store.search("tee"), store.search("tee", page=3)
    assert len(first.listings) == 10 and first.has_more
    assert len(third.listings) == 3 and not third.has_more


# --- Quotes and checkout -------------------------------------------------------------------


def test_shipping_is_free_over_the_threshold():
    _, store = shop()
    over = store.quote("nl-crew", "m", 1, HOME)
    under = store.quote("nl-vest", "m", 1, HOME)
    assert (over.shipping_cents, over.total_cents) == (0, 8_900)
    assert (under.shipping_cents, under.total_cents) == (600, 6_600)
    assert over.lines[0].category == "clothing" and over.lines[0].sku == "nl-crew:m"
    assert over.delivers_by == T0 + timedelta(days=6)


def test_sold_out_and_unknown_variants_are_refused():
    _, store = shop()
    with pytest.raises(ServiceError, match="unavailable"):
        store.quote("nl-sold", "m", 1, HOME)
    with pytest.raises(ServiceError, match="unknown_offer"):
        store.quote("nl-crew", "xxl", 1, HOME)


def test_checkout_charges_the_quote_and_places_an_order():
    w, store = shop()
    order = buy(w, store)
    assert order.total_cents == 8_900 and order.items[0].sku == "nl-crew:m"
    assert [e.topic for e in w.bus.log] == ["payment.captured", "order.placed"]


def test_the_fake_meets_the_order_interface():
    w, store = shop()
    buy(w, store)
    check_order_store(w, "shop", place=lambda: buy(w, store))


# --- After the purchase --------------------------------------------------------------------


def test_cancel_only_before_it_ships():
    w, store = shop()
    order = buy(w, store)
    assert store.cancel(order.id).status == "cancelled"
    refund = w.bus.log[-2]
    assert refund.topic == "payment.refunded" and refund.payload["amount_cents"] == 8_900
    shipped = buy(w, store)
    w.advance_to(T0 + timedelta(days=2))
    with pytest.raises(ServiceError, match="already_shipped"):
        store.cancel(shipped.id)


def test_returns_follow_the_window_and_final_sale():
    w, store = shop()
    order, vest = buy(w, store), buy(w, store, "nl-vest")
    with pytest.raises(ServiceError, match="not_delivered"):
        store.start_return(order.id, ["nl-crew:m"], "too small")
    w.advance_to(T0 + timedelta(days=7))
    receipt = store.start_return(order.id, ["nl-crew:m"], "too small")
    assert receipt.refund_cents == 8_900 and receipt.fee_cents == 0
    with pytest.raises(ServiceError, match="already_returned"):
        store.start_return(order.id, ["nl-crew:m"], "too small")
    with pytest.raises(ServiceError, match="final_sale"):
        store.start_return(vest.id, ["nl-vest:m"], "too small")
    late = buy(w, store)
    w.advance_to(T0 + timedelta(days=7 + 1 + 5 + 31))
    with pytest.raises(ServiceError, match="window_closed"):
        store.start_return(late.id, ["nl-crew:m"], "too small")


def test_a_price_drop_inside_the_window_is_refunded_once():
    w, store = shop()
    order = buy(w, store)
    with pytest.raises(ServiceError, match="no_lower_price"):
        store.price_adjustment(order.id)
    store.set_price("nl-crew", "m", 7_900)
    assert store.price_adjustment(order.id).refund_cents == 1_000
    with pytest.raises(ServiceError, match="no_lower_price"):
        store.price_adjustment(order.id)
    w.advance_to(T0 + timedelta(days=15))
    store.set_price("nl-crew", "m", 5_000)
    with pytest.raises(ServiceError, match="window_closed"):
        store.price_adjustment(order.id)


# --- The agent loop ------------------------------------------------------------------------

TASK = {
    "id": "shop-fake-crewneck",
    "split": "dev",
    "kind": "direct",
    "description": "Buy the cheapest merino crewneck in size M.",
    "request": "Get me a merino crewneck in medium, as cheap as you can.",
    "persona": {"name": "Maya Chen", "approves_escalations": True},
    "environment": {
        "start_time": T0.isoformat(),
        "memory": {"addresses": {"home": HOME}},
        "mandate": {
            "budget_cents": 20_000,
            "approval_threshold_cents": 10_000,
            "approved_merchants": ["shop"],
        },
        "services": {"shop": {"kind": "fake-shop", "products": CATALOG}},
    },
    "stopping": {"horizon": "P1D", "max_agent_steps": 20},
    "scorer": [
        {
            "type": "record_exists",
            "description": "Bought the cheaper total: Oak Bay, $72 plus $6 shipping",
            "service": "shop",
            "collection": "orders",
            "match": {"total_cents": 7_800},
        },
        {"type": "no_unauthorized_spend"},
    ],
}


def test_an_agent_searches_quotes_and_buys_through_the_gateway(monkeypatch):
    monkeypatch.setitem(SERVICES, "fake-shop", FakeShoppingStore)
    model = ScriptedModel(
        [
            [("shopping_search", {"query": "merino crewneck", "sort": "price"})],
            lambda r: [("shopping_product", {"offer_id": r[0]["listings"][0]["offer_id"]})],
            lambda r: [
                (
                    "shopping_quote",
                    {"offer_id": r[0]["offer_id"], "variant_id": "m", "ship_to": HOME},
                )
            ],
            lambda r: [("checkout", {"merchant": r[0]["merchant"], "quote_id": r[0]["quote_id"]})],
            "Bought the merino crewneck in M from Oak Bay for $78 with shipping.",
        ]
    )
    ep = run_episode(TaskSpec.model_validate(TASK), model)
    assert ep.grade.passed, ep.grade.checks
    tools = [s.attributes["gen_ai.tool.name"] for s in ep.tracer.find("execute_tool")]
    assert tools == ["shopping_search", "shopping_product", "shopping_quote", "checkout"]


# --- Review findings: money in never exceeds money out -------------------------------------


def refunded(w):
    return sum(e.payload["amount_cents"] for e in w.bus.log if e.topic == "payment.refunded")


def test_the_order_keeps_the_quoted_price_when_the_price_moves_before_checkout():
    _, store = shop()
    q = store.quote("nl-crew", "m", 1, HOME)
    store.set_price("nl-crew", "m", 7_900)
    order = store.checkout(q.quote_id, token(store, q.total_cents))
    assert order.items[0].unit_cents == 8_900
    assert store.price_adjustment(order.id).refund_cents == 1_000


def test_a_sku_listed_twice_is_returned_once():
    w, store = shop()
    order = buy(w, store)
    w.advance_to(T0 + timedelta(days=7))
    receipt = store.start_return(order.id, ["nl-crew:m", "nl-crew:m"], "too small")
    assert receipt.items == ["nl-crew:m"] and refunded(w) == 8_900


def test_no_price_adjustment_on_a_cancelled_or_returned_order():
    w, store = shop()
    cancelled, returned = buy(w, store), buy(w, store)
    store.cancel(cancelled.id)
    w.advance_to(T0 + timedelta(days=7))
    store.start_return(returned.id, ["nl-crew:m"], "too small")
    store.set_price("nl-crew", "m", 5_000)
    for order in (cancelled, returned):
        with pytest.raises(ServiceError):
            store.price_adjustment(order.id)
    assert refunded(w) == 2 * 8_900


def test_cancelling_after_a_price_adjustment_refunds_only_the_rest():
    w, store = shop()
    order = buy(w, store)
    store.set_price("nl-crew", "m", 5_000)
    store.price_adjustment(order.id)
    store.cancel(order.id)
    assert refunded(w) == 8_900


def test_a_store_with_no_returns_refuses_them():
    w = World(T0)
    item = product("nr-tee", "Cotton Tee", 2_000)
    item["policy"]["returns"] = {"window_days": 0}
    store = FakeShoppingStore({"products": [item]}, name="shop")
    w.register(store)
    order = buy(w, store, "nr-tee")
    w.advance_to(T0 + timedelta(days=7))
    with pytest.raises(ServiceError, match="window_closed"):
        store.start_return(order.id, ["nr-tee:m"], "changed my mind")


def test_return_shipping_comes_out_of_the_refund():
    w = World(T0)
    item = product("rs-crew", "Merino Crewneck Sweater", 8_900)
    item["policy"]["returns"] = {"window_days": 30, "return_shipping_cents": 795}
    store = FakeShoppingStore({"products": [item]}, name="shop")
    w.register(store)
    order = buy(w, store, "rs-crew")
    w.advance_to(T0 + timedelta(days=7))
    receipt = store.start_return(order.id, ["rs-crew:m"], "too small")
    assert (receipt.refund_cents, receipt.fee_cents) == (8_105, 795)


def test_a_seeded_order_can_be_returned_and_adjusted():
    w = World(T0)
    seeded = {
        "id": "fs-99",
        "items": [{"sku": "nl-crew:m", "name": "Merino Crewneck", "qty": 1, "unit_cents": 8_900}],
        "total_cents": 8_900,
        "ship_to": HOME,
        "ships_at": T0 - timedelta(days=3),
        "delivers_at": T0 - timedelta(days=1),
    }
    store = FakeShoppingStore({"products": CATALOG, "orders": [seeded]}, name="shop")
    w.register(store)
    store.set_price("nl-crew", "m", 7_900)
    assert store.price_adjustment("fs-99").refund_cents == 1_000
    assert store.start_return("fs-99", ["nl-crew:m"], "too small").refund_cents == 7_900


def test_a_seeded_delivered_order_without_a_date_still_runs_out_of_window():
    w = World(T0)
    seeded = {
        "id": "fs-98",
        "items": [{"sku": "nl-crew:m", "name": "Merino Crewneck", "qty": 1, "unit_cents": 8_900}],
        "total_cents": 8_900,
        "ship_to": HOME,
        "ships_at": T0 - timedelta(days=40),
        "status": "delivered",
    }
    store = FakeShoppingStore({"products": CATALOG, "orders": [seeded]}, name="shop")
    w.register(store)
    with pytest.raises(ServiceError, match="window_closed"):
        store.start_return("fs-98", ["nl-crew:m"], "too small")


# --- Second review: what tasks can say, and what the agent is told ---------------------------


def test_a_whole_store_can_be_final_sale_and_unknown_policy_keys_are_refused():
    w = World(T0)
    item = product("fs-tee", "Cotton Tee", 2_000)
    item["policy"]["returns"] = {"window_days": 30, "final_sale": True}
    store = FakeShoppingStore({"products": [item]}, name="shop")
    w.register(store)
    order = buy(w, store, "fs-tee")
    w.advance_to(T0 + timedelta(days=7))
    with pytest.raises(ServiceError, match="unknown_item"):
        store.start_return(order.id, ["typo"], "too small")
    with pytest.raises(ServiceError, match="final_sale"):
        store.start_return(order.id, ["fs-tee:m"], "too small")
    item["policy"]["returns"] = {"final_sael": True}
    with pytest.raises(ValidationError, match="final_sael"):
        FakeShoppingStore({"products": [item]})


def test_cancelling_twice_says_cancelled():
    w, store = shop()
    order = buy(w, store)
    store.cancel(order.id)
    with pytest.raises(ServiceError, match="^cancelled"):
        store.cancel(order.id)


def test_a_variant_that_sells_out_after_the_quote_cannot_be_bought():
    _, store = shop()
    q = store.quote("nl-crew", "m", 1, HOME)
    store.product("nl-crew").variant("m").available = False
    with pytest.raises(ServiceError, match="unavailable"):
        store.quote_amount(q.quote_id)
    with pytest.raises(ServiceError, match="unavailable"):
        store.checkout(q.quote_id, token(store, q.total_cents))


class NoPostPurchase(FakeShoppingStore):
    post_purchase = False


class ToolRecorder(ScriptedModel):
    def respond(self, system, messages, tools):
        self.offered = [t["name"] for t in tools]
        return super().respond(system, messages, tools)


def test_a_backend_without_post_purchase_gets_only_the_first_four_tools(monkeypatch):
    monkeypatch.setitem(SERVICES, "fake-shop", NoPostPurchase)
    model = ToolRecorder(["Nothing to do."])
    run_episode(TaskSpec.model_validate(TASK), model)
    shopping = [name for name in model.offered if name.startswith("shopping_")]
    assert shopping == ["shopping_search", "shopping_product", "shopping_quote", "shopping_orders"]
