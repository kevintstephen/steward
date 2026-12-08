import json

import pytest

from steward.sandbox import ServiceError
from steward.shopping.ids import group_id, normalize_title, offer_id
from steward.shopping.index import CatalogIndex, build, main


def raw(store, sku, title, price, **over):
    """A product as a capture stores it: no group_id, no policy."""
    return {
        "offer_id": offer_id(store, sku),
        "title": title,
        "brand": over.pop("brand", "Northline"),
        "store": store,
        "category": over.pop("category", "sweaters"),
        "variants": [{"variant_id": "m", "options": {"size": "M"}, "price_cents": price}],
        "url": f"https://{store}/products/{sku}",
        **over,
    }


def write_capture(root, name, pages=(), catalogs=None, policies=None):
    capture = root / name
    (capture / "pages").mkdir(parents=True)
    for i, product in enumerate(pages):
        (capture / "pages" / f"{i:04}.json").write_text(json.dumps({"product": product}))
    (capture / "catalogs").mkdir()
    for domain, products in (catalogs or {}).items():
        lines = "\n".join(json.dumps(p) for p in products) + "\n"
        (capture / "catalogs" / f"{domain}.jsonl").write_text(lines)
    (capture / "policies").mkdir()
    for domain, policy in (policies or {}).items():
        (capture / "policies" / f"{domain}.json").write_text(json.dumps({"policy": policy}))
    return capture


NORTHLINE = [
    raw("northline.example", "crew", "Merino Crewneck Sweater", 8_900, gtin="00012345"),
    raw("northline.example", "vest", "Merino Sweater Vest", 6_000),
    raw(
        "northline.example",
        "sock",
        "Hiking Socks",
        1_800,
        category="socks",
        specs={"material": "merino wool"},
    ),
    raw(
        "northline.example",
        "tee",
        "Cotton Tee",
        2_500,
        category="shirts",
        description="Pairs well with a merino crewneck. " + "Soft cotton jersey. " * 20,
    ),
]
OAKBAY = [raw("oakbay.example", "c-1", "Merino Crew Neck Sweater", 7_200, gtin="12345")]
POLICIES = {
    "northline.example": {"store": "northline.example", "verified_by": "pranav"},
    "oakbay.example": {"store": "oakbay.example", "shipping": {"flat_cents": 600}},
}


@pytest.fixture
def index(tmp_path):
    capture = write_capture(
        tmp_path,
        "cap-a",
        pages=OAKBAY,
        catalogs={"northline.example": NORTHLINE},
        policies=POLICIES,
    )
    build([capture], tmp_path / "v1")
    index = CatalogIndex(tmp_path / "v1")
    yield index
    index.close()


def ids(page):
    return [x.offer_id for x in page.listings]


def oid(store, sku):
    return offer_id(store, sku)


# --- Ids -----------------------------------------------------------------------------------


def test_the_same_item_groups_by_gtin_then_mpn_then_brand_and_title():
    assert normalize_title("Merino Crew-Neck, Navy") == "merino crew neck navy"
    assert group_id("A", "x", gtin="00012345") == group_id("B", "y", gtin="12345")
    assert group_id("Acme", "x", mpn="K-1") == group_id("ACME", "y", mpn="k-1")
    assert group_id("Acme", "Crew Neck!") == group_id("acme", "crew neck")
    assert group_id("Acme", "Crew Neck") != group_id("Other", "Crew Neck")
    assert offer_id("Shop.example", "1") == offer_id("shop.example", "1")


# --- Build ---------------------------------------------------------------------------------


def test_a_build_writes_counts_and_flags_stores_without_a_policy(tmp_path):
    capture = write_capture(
        tmp_path, "cap-a", pages=OAKBAY, catalogs={"northline.example": NORTHLINE}
    )
    manifest = build([capture], tmp_path / "v1")
    assert manifest["captures"] == ["cap-a"]
    assert manifest["counts"] == {
        "products": 5,
        "stores": 2,
        "groups": 4,
        "stores_without_policy": 2,
    }
    index = CatalogIndex(tmp_path / "v1")
    try:
        assert index.policy("oakbay.example").verified_by is None
    finally:
        index.close()


def test_products_get_their_group_and_their_store_policy(index):
    crew, oak = (
        index.product(oid("northline.example", "crew")),
        index.product(oid("oakbay.example", "c-1")),
    )
    assert crew.group_id == oak.group_id
    assert {p.store for p in index.group(crew.group_id)} == {"northline.example", "oakbay.example"}
    assert oak.policy.shipping.flat_cents == 600 and crew.policy.verified_by == "pranav"


def test_a_later_capture_replaces_an_earlier_copy(tmp_path):
    first = write_capture(tmp_path, "cap-a", catalogs={"northline.example": NORTHLINE})
    cheaper = raw("northline.example", "crew", "Merino Crewneck Sweater", 7_900, gtin="00012345")
    second = write_capture(tmp_path, "cap-b", pages=[cheaper])
    build([first, second], tmp_path / "v1")
    index = CatalogIndex(tmp_path / "v1")
    try:
        assert index.product(cheaper["offer_id"]).variants[0].price_cents == 7_900
    finally:
        index.close()


def test_a_store_keeps_one_product_per_group(tmp_path):
    twins = [
        raw("northline.example", "crew-a", "Merino Crewneck Sweater", 8_900),
        raw("northline.example", "crew-b", "Merino Crewneck Sweater", 8_500),
    ]
    capture = write_capture(tmp_path, "cap-a", catalogs={"northline.example": twins})
    assert build([capture], tmp_path / "v1")["counts"]["products"] == 1
    index = CatalogIndex(tmp_path / "v1")
    try:
        kept = min(t["offer_id"] for t in twins)
        assert ids(index.search("crewneck")) == [kept]
    finally:
        index.close()


def test_the_same_captures_build_the_same_index(tmp_path):
    capture = write_capture(
        tmp_path,
        "cap-a",
        pages=OAKBAY,
        catalogs={"northline.example": NORTHLINE},
        policies=POLICIES,
    )
    first = build([capture], tmp_path / "one")["sha256"]
    assert build([capture], tmp_path / "two")["sha256"] == first


# --- Search --------------------------------------------------------------------------------


def test_title_matches_rank_above_description_and_spec_matches(index):
    found = ids(index.search("merino crewneck"))
    crew = oid("northline.example", "crew")
    assert found[0] == crew
    assert found.index(oid("northline.example", "vest")) < found.index(
        oid("northline.example", "sock")
    )
    assert oid("northline.example", "tee") in found  # only its description says merino


def test_stemming_matches_plural_and_singular(index):
    assert oid("northline.example", "sock") in ids(index.search("sock"))


def test_filters_by_price_and_store(index):
    assert set(ids(index.search("merino", max_price_cents=7_000))) == {
        oid("northline.example", "vest"),
        oid("northline.example", "sock"),
        oid("northline.example", "tee"),
    }
    assert ids(index.search("sweater", store="oakbay.example")) == [oid("oakbay.example", "c-1")]


def test_sort_by_price_is_cheapest_first(index):
    prices = [x.price_cents for x in index.search("merino", sort="price").listings]
    assert prices == sorted(prices)


def test_listings_carry_a_short_snippet(index):
    tee = next(x for x in index.search("cotton").listings if x.title == "Cotton Tee")
    assert tee.snippet.endswith("...") and len(tee.snippet) <= 163


def test_pages_hold_ten(tmp_path):
    tees = [
        raw("tees.example", f"t{i}", f"Cotton Tee {i}", 2_000 + i, category="shirts")
        for i in range(23)
    ]
    capture = write_capture(tmp_path, "cap-a", catalogs={"tees.example": tees})
    build([capture], tmp_path / "v1")
    index = CatalogIndex(tmp_path / "v1")
    try:
        pages = [index.search("tee", page=n) for n in (1, 2, 3)]
        assert [len(p.listings) for p in pages] == [10, 10, 3]
        assert [p.has_more for p in pages] == [True, True, False]
        assert len({o for p in pages for o in ids(p)}) == 23
        assert index.search("tee", page=4).listings == []
    finally:
        index.close()


def test_unknown_words_and_offers_are_errors(index):
    with pytest.raises(ServiceError, match="no_results"):
        index.search("parka")
    with pytest.raises(ServiceError, match="no_results"):
        index.search("!!!")
    with pytest.raises(ServiceError, match="unknown_offer"):
        index.product("o-nope")


def test_the_command_line_builds_and_searches(tmp_path, capsys):
    capture = write_capture(tmp_path, "cap-a", catalogs={"northline.example": NORTHLINE})
    assert main(["build", str(capture), "--out", str(tmp_path / "v1")]) == 0
    assert '"products": 4' in capsys.readouterr().out
    assert main(["search", str(tmp_path / "v1"), "merino crewneck", "--max-price", "9000"]) == 0
    assert "Merino Crewneck Sweater" in capsys.readouterr().out.splitlines()[0]
    assert main(["search", str(tmp_path / "v1"), "parka"]) == 1
