"""The capture command (S5), end to end against fake SerpApi and fake store pages. No network."""

from __future__ import annotations

import gzip
import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml
from test_shopping_pages import JSON_LD_PAGE, SHOPIFY, FakeWeb
from test_shopping_search import KEY, FakeSerpApi

from steward.agent.model import ScriptedModel
from steward.shopping import ids
from steward.shopping.capture import (
    STOCK_NOTE,
    Capture,
    Errand,
    Options,
    RecordingFetch,
    load_errands,
    main,
    store_product_path,
)
from steward.shopping.index import CatalogIndex, build
from steward.shopping.live.pages import PageReader
from steward.shopping.live.search import SerpApiSearch

NOW = datetime(2026, 12, 8, 18, tzinfo=UTC)
MUG = (
    '<script type="application/ld+json">{"@type":"Product","name":"Stoneware Mug","brand":"Kiln",'
    '"offers":{"@type":"Offer","price":"24.00","priceCurrency":"USD"}}</script>'
)
CATALOG_PAGE = json.dumps(
    {
        "products": [
            {**json.loads(SHOPIFY), "variants": json.loads(SHOPIFY)["variants"]},
            {
                "id": 7002,
                "title": "Wool Beanie",
                "handle": "wool-beanie",
                "vendor": "Woolly Goods",
                "product_type": "Hats",
                "options": [{"name": "Title"}],
                "variants": [
                    {
                        "id": 51,
                        "title": "Default Title",
                        "option1": "Default Title",
                        "price": "32.00",
                        "available": True,
                    }
                ],
            },
        ]
    }
)
STORES = {
    "https://woollygoods.example/products/merino-crew.js": SHOPIFY,
    "https://basics.example/products/merino-crew.js": SHOPIFY,
    "https://bigoutdoor.example/p/woolly-merino-crew": JSON_LD_PAGE,
    "https://mugs.example/mug": MUG,  # the errand's bought item; no stock shown
    "https://woollygoods.example/products.json?limit=250&page=1": CATALOG_PAGE,
}


def errand_file(tmp_path: Path, **over) -> Path:
    data = {
        "id": "kevin-01",
        "author": "kevin",
        "area": "apparel",
        "request": "Get me merino crew socks, medium, under $25.",
        "constraints": {"stated": ["merino", "size M"], "unstated": ["free returns"]},
        "searches": ["merino wool crew socks"],
        "bought": {"product": "Stoneware Mug", "url": "https://mugs.example/mug"},
        **over,
    }
    path = tmp_path / f"{data['id']}.yaml"
    path.write_text(yaml.safe_dump(data))
    return path


def setup(tmp_path, options=None, serpapi=None, model=None, name="cap-1"):
    options = options or Options()
    serpapi = serpapi or FakeSerpApi()
    search = SerpApiSearch(KEY, fetch=serpapi, cache_dir=tmp_path / "cache", clock=lambda: NOW)
    web = FakeWeb(dict(STORES))
    recorder = RecordingFetch(web)
    pages = PageReader(fetch=recorder, clock=lambda: NOW, sleep=lambda s: None)
    out = tmp_path / "captures" / name
    capture = Capture(out, search, pages, recorder, options, model=model, clock=lambda: NOW)
    return capture, out, serpapi, web


def lines(path: Path) -> list[dict]:
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def test_one_errand_end_to_end(tmp_path):
    capture, out, _, _ = setup(tmp_path)
    manifest = capture.run(load_errands([errand_file(tmp_path)]))

    assert manifest["errands"]["kevin-01"]["status"] == "done"
    assert manifest["serpapi_billed"] == 2  # the search, and Google's offers for Woolly's socks
    woolly = ids.offer_id("woollygoods.example", "/products/merino-crew")
    basics = ids.offer_id("basics.example", "/products/merino-crew")
    big = ids.offer_id("bigoutdoor.example", "/p/woolly-merino-crew")
    mug = ids.offer_id("mugs.example", "/mug")
    assert {p.stem for p in (out / "pages").glob("*.json")} == {woolly, basics, big, mug}

    page = json.loads((out / "pages" / f"{woolly}.json").read_text())
    product = page["product"]
    assert product["store"] == "woollygoods.example" and product["offer_id"] == woolly
    assert [v["available"] for v in product["variants"]] == [True, False, True]
    assert page["store_name"] == "Woolly Goods" and page["query"] == "merino wool crew socks"
    raw = gzip.decompress((out / "pages" / f"{woolly}.html.gz").read_bytes())
    assert product["source"]["raw_sha256"] == hashlib.sha256(raw).hexdigest()

    mug_page = json.loads((out / "pages" / f"{mug}.json").read_text())
    assert mug_page["product"]["variants"][0]["available"] is True
    assert STOCK_NOTE in mug_page["notes"]

    failures = lines(out / "failures.jsonl")
    assert [(f["url"], f["code"]) for f in failures] == [
        ("https://trailsocks.example/products/merino-crew-3pk", "page_not_found")
    ]

    (errand,) = lines(out / "errands.jsonl")
    assert errand["bought_offer_id"] == mug
    listings = errand["queries"][0]["listings"]
    assert [x["store"] for x in listings] == ["Trail Socks Co", "Woolly Goods", "Basics"]
    assert listings[0]["sponsored"] is True and listings[0]["offer_ids"] == []
    assert listings[1]["offer_ids"] == [woolly, big]  # every store Google listed for it
    assert listings[2]["offer_ids"] == [basics]

    searches = lines(out / "searches.jsonl.gz")
    assert [s["request"]["engine"] for s in searches] == [
        "google_shopping",
        "google_immersive_product",
    ]
    for path in out.rglob("*"):
        if path.is_file():
            data = path.read_bytes()
            text = gzip.decompress(data) if path.suffix == ".gz" else data
            assert KEY.encode() not in text, path


def test_the_index_builds_from_a_capture_and_finds_its_products(tmp_path):
    capture, out, _, _ = setup(tmp_path)
    capture.run(load_errands([errand_file(tmp_path)]))
    manifest = build([out], tmp_path / "index" / "v1")
    assert manifest["counts"]["products"] == 4
    assert manifest["counts"]["stores_without_policy"] == 4  # until the policy reader (S4)
    index = CatalogIndex(tmp_path / "index" / "v1")
    stores = {h.store for h in index.matches("merino crew sock")}
    assert {"woollygoods.example", "basics.example"} <= stores


def test_a_rerun_skips_finished_errands_and_spends_nothing(tmp_path):
    capture, out, serpapi, _ = setup(tmp_path)
    errands = load_errands([errand_file(tmp_path)])
    capture.run(errands)
    asked = len(serpapi.urls)
    again, _, _, web = setup(tmp_path, serpapi=serpapi)
    manifest = again.run(errands)
    assert len(serpapi.urls) == asked and web.asked == []
    assert len(lines(out / "errands.jsonl")) == 1 and manifest["serpapi_billed"] == 2


def test_the_budget_stops_before_a_billed_search_and_a_rerun_finishes(tmp_path):
    capture, _, serpapi, _ = setup(tmp_path, Options(budget=1))
    errands = load_errands([errand_file(tmp_path)])
    manifest = capture.run(errands)
    assert manifest["errands"]["kevin-01"]["status"] == "started"
    assert "budget of 1" in manifest["stopped"] and len(serpapi.urls) == 1
    more, _, _, _ = setup(tmp_path, Options(budget=5), serpapi=serpapi)
    manifest = more.run(errands)
    assert manifest["errands"]["kevin-01"]["status"] == "done" and "stopped" not in manifest
    assert manifest["serpapi_billed"] == 2  # the first search came from the cache


def test_resuming_with_other_options_is_refused(tmp_path):
    capture, _, _, _ = setup(tmp_path)
    capture.run(load_errands([errand_file(tmp_path)]))
    with pytest.raises(ValueError, match="other options"):
        setup(tmp_path, Options(listings=5))


def test_catalogs_pull_each_shopify_store_once_and_pages_win_in_the_index(tmp_path):
    capture, out, _, _ = setup(tmp_path, Options(catalogs=True, catalog_cap=10))
    manifest = capture.run(load_errands([errand_file(tmp_path)]))
    assert manifest["catalogs"] == {"basics.example": 0, "woollygoods.example": 2}
    catalog = lines(out / "catalogs" / "woollygoods.example.jsonl")
    beanie = ids.offer_id("woollygoods.example", "/products/wool-beanie")
    assert [p["offer_id"] for p in catalog][1] == beanie
    index = build([out], tmp_path / "index" / "v1")
    assert index["counts"]["products"] == 5  # the socks once (the page), plus the beanie


def test_the_catalog_cap_is_respected(tmp_path):
    capture, out, _, _ = setup(tmp_path, Options(catalogs=True, catalog_cap=1))
    capture.run(load_errands([errand_file(tmp_path)]))
    assert len(lines(out / "catalogs" / "woollygoods.example.jsonl")) == 1


def test_a_dry_run_spends_nothing(tmp_path):
    capture, _, serpapi, web = setup(tmp_path)
    plan = capture.plan(load_errands([errand_file(tmp_path)]))
    assert plan["searches"] == 1 and plan["searches_billed_at_most"] == 1
    assert plan["offers_lookups_at_most"] == 10
    assert serpapi.urls == [] and web.asked == []


def test_a_model_can_add_searches_without_repeating_ones_typed(tmp_path):
    model = ScriptedModel(
        [
            [
                (
                    "record_searches",
                    {"searches": ["Merino  wool crew socks", "merino socks men", "wool crew sock"]},
                )
            ]
        ]
    )
    capture, out, _, _ = setup(tmp_path, Options(variations=2), model=model)
    capture.run(load_errands([errand_file(tmp_path)]))
    (errand,) = lines(out / "errands.jsonl")
    assert [q["query"] for q in errand["queries"]] == [
        "merino wool crew socks",
        "merino socks men",
        "wool crew sock",
    ]


def test_errands_load_from_the_template_shape_and_skip_the_template(tmp_path):
    template = Path(__file__).parents[1] / "data" / "errands" / "TEMPLATE.yaml"
    errand = Errand.model_validate(yaml.safe_load(template.read_text()))
    assert errand.searches and errand.bought.url.startswith("https://")
    assert load_errands([template]) == []
    one = errand_file(tmp_path)
    copy = tmp_path / "copy.yaml"
    copy.write_text(one.read_text())
    with pytest.raises(ValueError, match="twice"):
        load_errands([one, copy])


@pytest.mark.parametrize(
    "url, path",
    [
        ("https://s.example/products/merino-crew?variant=41", "/products/merino-crew"),
        ("https://s.example/collections/socks/products/merino-crew", "/products/merino-crew"),
        ("https://s.example/products/merino-crew.js", "/products/merino-crew"),
        ("https://s.example/jackets/halden/", "/jackets/halden"),
        ("https://s.example", "/"),
    ],
)
def test_the_stores_own_product_id(url, path):
    assert store_product_path(url) == path


def test_the_command_needs_a_key_and_a_dry_run_spends_nothing(tmp_path, monkeypatch, capsys):
    path = errand_file(tmp_path)
    monkeypatch.delenv("SERPAPI_API_KEY", raising=False)
    with pytest.raises(SystemExit):
        main([str(path), "--id", "cap-x", "--out-root", str(tmp_path)])
    monkeypatch.setenv("SERPAPI_API_KEY", "sk-test")
    assert main([str(path), "--id", "cap-x", "--out-root", str(tmp_path), "--dry-run"]) == 0
    assert '"errands": [\n    "kevin-01"' in capsys.readouterr().out
    with pytest.raises(SystemExit):
        main([str(path), "--id", "../escape", "--out-root", str(tmp_path), "--dry-run"])
