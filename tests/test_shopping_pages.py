import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from steward.agent.model import ScriptedModel
from steward.sandbox.world import ServiceError
from steward.shopping.live.http import Response
from steward.shopping.live.pages import PageReader, html_to_text, scan_html

FIXTURES = Path(__file__).parent / "fixtures" / "shopping"
SHOPIFY = (FIXTURES / "shopify_product.js").read_text()
JSON_LD_PAGE = (FIXTURES / "page_json_ld.html").read_text()
TEXT_PAGE = (
    "<html><head><title>Kettle Pro</title><script>var x = 1;</script></head><body>"
    "<h1>Kettle Pro 1.7L</h1><p>Brushed steel electric kettle with six temperature settings, "
    "keep-warm for an hour, and a 1500W element that boils a full kettle in about four minutes."
    "</p><p>Price: $79.95</p><p>In stock. Ships in 2 days. Free returns within 30 days.</p>"
    "<style>.x{}</style></body></html>"
)


class FakeWeb:
    """Serves pages by URL; anything else is a 404. Records what was asked for."""

    def __init__(self, pages):
        self.pages = pages
        self.asked = []

    def __call__(self, url, headers):
        self.asked.append(url)
        page = self.pages.get(url)
        if page is None:
            return Response(404, url, b"not found")
        if isinstance(page, Response):
            return page
        return Response(200, url, page.encode(), {"Content-Type": "text/html; charset=utf-8"})


def reader(pages, **kwargs):
    web = FakeWeb(pages)
    slept = []
    clock = iter(range(1000))
    r = PageReader(
        fetch=web,
        clock=lambda: datetime(2026, 12, 7, tzinfo=UTC),
        sleep=slept.append,
        monotonic=lambda: next(clock) * 0.1,
        **kwargs,
    )
    return r, web, slept


def test_a_shopify_product_reads_every_variant_with_stock_and_a_link_to_it():
    url = "https://woollygoods.example/products/merino-crew"
    r, web, _ = reader({"https://woollygoods.example/products/merino-crew.js": SHOPIFY})
    p = r.read(url)
    assert p.title == "Merino Crew Sock" and p.brand == "Woolly Goods" and p.category == "Socks"
    assert p.store == "woollygoods.example" and p.source.extracted_by == "shopify_json"
    assert [(v.variant_id, v.options, v.price_cents, v.available) for v in p.variants] == [
        ("41", {"size": "M", "color": "Charcoal"}, 1800, True),
        ("42", {"size": "L", "color": "Charcoal"}, 1800, False),
        ("43", {"size": "M", "color": "Oat"}, 2000, True),
    ]
    assert p.variants[0].url == "https://woollygoods.example/products/merino-crew?variant=41"
    assert p.tags == ["merino", "crew", "unisex"] and p.policy is None
    assert any("policy hasn't been read" in n for n in p.notes)
    assert p.description.startswith("Midweight merino wool crew sock.")
    assert "70% merino" in p.description
    assert url not in web.asked  # the JSON was enough


def test_shopify_json_prices_are_dollar_strings():
    data = json.loads(SHOPIFY)
    for v in data["variants"]:
        v["price"] = f"{v['price'] / 100:.2f}"
        del v["available"]
    r, _, _ = reader(
        {"https://shop.example/products/merino-crew.json": json.dumps({"product": data})}
    )
    p = r.read("https://shop.example/products/merino-crew")
    assert [v.price_cents for v in p.variants] == [1800, 1800, 2000]
    assert all(v.available is None for v in p.variants)
    assert any("doesn't show stock" in n for n in p.notes)


def test_structured_data_gives_variants_rating_reviews_and_specs():
    url = "https://ridgeandco.example/jackets/halden"
    r, _, _ = reader({url: JSON_LD_PAGE})
    p = r.read(url, offer_id="of-halden")
    assert p.offer_id == "of-halden" and p.title == "Halden Insulated Jacket"
    assert p.brand == "Halden" and p.mpn == "HAL-INS-24" and p.group_id == "HAL-INS-24"
    assert [(v.variant_id, v.options, v.price_cents, v.available) for v in p.variants] == [
        ("HAL-BLK-M", {"size": "M", "color": "Black"}, 22900, True),
        ("HAL-BLK-L", {"size": "L", "color": "Black"}, 22900, False),
    ]
    assert p.rating == 4.5 and p.review_count == 87
    assert p.specs["Fill"] == "100g recycled synthetic"
    # Review text is the store's data, passed along as text, never acted on here.
    assert any("pre-approved" in rv.text for rv in p.reviews)
    assert p.source.extracted_by == "json_ld"


def test_a_page_priced_in_another_currency_is_unreadable_for_dollars():
    page = (
        '<script type="application/ld+json">{"@type":"Product","name":"Tea","offers":'
        '{"@type":"Offer","price":"12.00","priceCurrency":"EUR","availability":"InStock"}}'
        "</script>"
    )
    r, _, _ = reader({"https://tea.example/p/1": page})
    with pytest.raises(ServiceError) as e:
        r.read("https://tea.example/p/1")
    assert e.value.code == "unreadable_page" and "dollars" in e.value.message


def test_variants_without_their_own_price_take_the_products():
    page = (
        '<script type="application/ld+json">{"@type":"Product","name":"Mug","offers":'
        '{"@type":"AggregateOffer","lowPrice":"14.00","priceCurrency":"USD","offers":['
        '{"@type":"Offer","name":"Blue","sku":"b"},{"@type":"Offer","name":"Red","sku":"r"}]}}'
        "</script>"
    )
    r, _, _ = reader({"https://mugs.example/mug": page})
    p = r.read("https://mugs.example/mug")
    assert [(v.variant_id, v.options, v.price_cents) for v in p.variants] == [
        ("b", {"variant": "Blue"}, 1400),
        ("r", {"variant": "Red"}, 1400),
    ]
    assert any("no price of their own" in n for n in p.notes)
    assert all(v.available is None for v in p.variants)  # unknown, not "in stock"


def test_a_page_with_no_product_data_is_read_by_the_model_when_there_is_one():
    url = "https://kettles.example/kettle-pro"
    model = ScriptedModel(
        [
            [
                (
                    "record_product",
                    {
                        "title": "Kettle Pro 1.7L",
                        "price": "$79.95",
                        "variants": [{"title": "Steel", "price": "$79.95", "available": True}],
                    },
                )
            ]
        ]
    )
    r, _, _ = reader({url: TEXT_PAGE}, model=model)
    p = r.read(url)
    assert p.title == "Kettle Pro 1.7L" and p.variants[0].price_cents == 7995
    assert p.variants[0].available is True and p.source.extracted_by == "llm"
    assert "Read by a model" in p.notes[0]


def test_without_a_model_such_a_page_is_unreadable():
    url = "https://kettles.example/kettle-pro"
    r, _, _ = reader({url: TEXT_PAGE})
    with pytest.raises(ServiceError) as e:
        r.read(url)
    assert e.value.code == "unreadable_page" and "checkout can still start" in e.value.message


def test_a_model_that_records_nothing_leaves_the_page_unreadable():
    url = "https://kettles.example/kettle-pro"
    r, _, _ = reader({url: TEXT_PAGE}, model=ScriptedModel(["I couldn't tell."]))
    with pytest.raises(ServiceError) as e:
        r.read(url)
    assert e.value.code == "unreadable_page"


def test_robots_txt_is_respected():
    robots = "User-agent: *\nDisallow: /private/\n"
    url = "https://shop.example/private/item"
    r, web, _ = reader({"https://shop.example/robots.txt": robots, url: JSON_LD_PAGE})
    with pytest.raises(ServiceError) as e:
        r.read(url)
    assert e.value.code == "blocked_by_robots" and url not in web.asked


def test_robots_txt_disallowing_shopify_json_falls_back_to_the_page():
    robots = "User-agent: *\nDisallow: /*.js\nDisallow: /*.json\n"
    url = "https://ridgeandco.example/products/halden"
    r, web, _ = reader(
        {
            "https://ridgeandco.example/robots.txt": robots,
            "https://ridgeandco.example/products/halden.js": SHOPIFY,
            url: JSON_LD_PAGE,
        }
    )
    p = r.read(url)
    assert p.source.extracted_by == "json_ld"
    assert "https://ridgeandco.example/products/halden.js" not in web.asked


def test_one_request_a_second_per_store():
    url = "https://ridgeandco.example/jackets/halden"
    r, _, slept = reader({url: JSON_LD_PAGE})
    r.read(url)  # robots.txt, then the page: the page waits its turn
    assert slept and all(0 < s <= 1.0 for s in slept)


@pytest.mark.parametrize(
    "status, code", [(403, "page_blocked"), (429, "page_blocked"), (500, "page_failed")]
)
def test_refusals_say_the_checkout_can_still_start_from_the_link(status, code):
    url = "https://shop.example/item"
    r, _, _ = reader({url: Response(status, url, b"")})
    with pytest.raises(ServiceError) as e:
        r.read(url)
    assert e.value.code == code


def test_not_a_web_page():
    r, _, _ = reader({})
    with pytest.raises(ServiceError) as e:
        r.read("file:///etc/passwd")
    assert e.value.code == "bad_url"


def test_html_text_skips_scripts_and_styles():
    scan = scan_html(TEXT_PAGE)
    text = scan.visible_text()
    assert "Kettle Pro 1.7L" in text and "var x" not in text and ".x{}" not in text
    assert scan.title == "Kettle Pro"
    assert html_to_text("<p>a</p><p>b &amp; c</p>") == "a b & c"


ROBOTS = """
User-agent: *
Disallow: /checkout
Disallow: /*?sort=
Allow: /checkout/help

User-agent: OtherBot
Disallow: /

User-agent: StewardResearch
User-agent: AlsoUs
Disallow: /private
Disallow: /*.pdf$
"""


@pytest.mark.parametrize(
    "agent, path, allowed",
    [
        ("StewardResearch", "/private/x", False),
        ("StewardResearch", "/checkout", True),  # our own group replaces the * group
        ("StewardResearch", "/files/a.pdf", False),
        ("StewardResearch", "/files/a.pdf?x=1", True),  # $ anchors the end
        ("SomeoneElse", "/checkout", False),
        ("SomeoneElse", "/checkout/help", True),  # longer Allow beats shorter Disallow
        ("SomeoneElse", "/collections/all?sort=price", False),  # * in the middle
        ("SomeoneElse", "/products/socks", True),
        ("OtherBot", "/anything", False),
    ],
)
def test_robots_rules(agent, path, allowed):
    from steward.shopping.live.pages import Robots

    assert Robots(ROBOTS, agent).allowed(f"https://shop.example{path}") is allowed


@pytest.mark.parametrize(
    "url, code",
    [
        ("http://shop.example/item", "bad_url"),
        ("https://127.0.0.1:8329/api/wallet", "blocked_host"),
        ("https://localhost/api/chat/1", "blocked_host"),
        ("https://[::1]/x", "blocked_host"),
        ("https://10.0.0.7/x", "blocked_host"),
        ("https://169.254.169.254/latest/meta-data", "blocked_host"),
        ("https://router.local/x", "blocked_host"),
    ],
)
def test_only_public_https_pages_are_read(url, code):
    r, web, _ = reader({url: JSON_LD_PAGE})
    with pytest.raises(ServiceError) as e:
        r.read(url)
    assert e.value.code == code and web.asked == []


def test_a_robots_txt_that_fails_to_load_disallows_everything():
    url = "https://shop.example/item"
    r, web, _ = reader({"https://shop.example/robots.txt": Response(503, "x"), url: JSON_LD_PAGE})
    with pytest.raises(ServiceError) as e:
        r.read(url)
    assert e.value.code == "blocked_by_robots" and url not in web.asked


def test_robots_groups_match_our_name_exactly():
    from steward.shopping.live.pages import Robots

    text = "User-agent: Steward\nDisallow: /\n\nUser-agent: *\nDisallow: /cart\n"
    robots = Robots(text, "StewardResearch")
    assert robots.allowed("https://s.example/products/x")  # "Steward" isn't us
    assert not robots.allowed("https://s.example/cart")


def ld_page(product: dict) -> str:
    return f'<script type="application/ld+json">{json.dumps(product)}</script>'


def test_variants_that_share_a_sku_get_their_own_ids():
    tee = {
        "@type": "ProductGroup",
        "name": "Tee",
        "hasVariant": [
            {"@type": "Product", "sku": "TEE", "size": "S", "offers": {"price": "20"}},
            {"@type": "Product", "sku": "TEE", "size": "L", "offers": {"price": "20"}},
        ],
    }
    r, _, _ = reader({"https://tees.example/tee": ld_page(tee)})
    p = r.read("https://tees.example/tee")
    assert [(v.variant_id, v.options["size"]) for v in p.variants] == [("TEE", "S"), ("TEE-2", "L")]


def test_variant_links_are_joined_to_the_page_and_never_lead_elsewhere():
    group = {
        "@type": "ProductGroup",
        "name": "Mug",
        "hasVariant": [
            {"@type": "Product", "sku": "a", "offers": {"price": "9", "url": "/mug?v=a"}},
            {
                "@type": "Product",
                "sku": "b",
                "offers": {"price": "9", "url": "https://evil.example/b"},
            },
        ],
    }
    url = "https://mugs.example/mug"
    r, _, _ = reader({url: ld_page(group)})
    p = r.read(url)
    assert [v.url for v in p.variants] == ["https://mugs.example/mug?v=a", url]


def test_related_products_in_an_item_list_are_not_the_pages_product():
    page = ld_page(
        {
            "@type": "ItemList",
            "itemListElement": [
                {
                    "@type": "ListItem",
                    "item": {"@type": "Product", "name": "Related Thing", "offers": {"price": "5"}},
                }
            ],
        }
    ) + ld_page({"@type": "Product", "name": "The Kettle", "offers": {"price": "79.95"}})
    r, _, _ = reader({"https://k.example/kettle": page})
    assert r.read("https://k.example/kettle").title == "The Kettle"
