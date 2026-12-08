"""Write the synthetic capture 2026-12-09-synthetic-b: more stores and near-duplicates for v1.

    uv run python data/captures/2026-12-09-synthetic-b/make_capture.py

Like 2026-12-08-synthetic-a, every store and brand is fictional and each category is modeled on
an errand in data/errands/. The index v1-synthetic is built from both captures, oldest first:

    uv run python -m steward.shopping.index build data/captures/2026-12-08-synthetic-a \
        data/captures/2026-12-09-synthetic-b --out data/index/v1-synthetic

What this capture adds:
- seven stores, with policies chosen so totals differ from listed prices: per-item shipping
  (copperkettle), free shipping over a threshold (parcelpeak, beanline, atelierrow, liftdepot), and
  fast but flat-rate shipping (swiftship, cinchsupply);
- the same products at more stores (same MPN, so the same group), for best-total and late-delivery
  tasks;
- near-duplicates that fail one spec: 18 oz vs 20 oz, single-wall vs insulated, hand-wash only,
  ground vs whole bean, decaf, a 28 oz bag, top-grain vs full-grain, a casual belt;
- re-captures of some synthetic-a products with one more spec read from the page
  (`dishwasher_safe` on tumblers, `decaf` on coffee). A later capture replaces the same offer_id.

The script only writes files under this folder; rerunning it rewrites them identically.
"""

from __future__ import annotations

import json
from pathlib import Path

HERE = Path(__file__).parent
CAPTURE_A = HERE.parent / "2026-12-08-synthetic-a"


def _offer_id(domain: str, sku: str) -> str:
    # Same as steward.shopping.ids.offer_id; repeated so the script runs without the package.
    import hashlib

    return "o-" + hashlib.sha256(f"{domain.casefold()}|{sku}".encode()).hexdigest()[:12]


POLICIES = {
    # Per-item shipping, so it looks cheap for one and costs more for several.
    "copperkettle.example": {
        "shipping": {"per_item_cents": 350, "days_min": 2, "days_max": 4},
        "returns": {"window_days": 30},
    },
    "parcelpeak.example": {
        "shipping": {"flat_cents": 899, "free_over_cents": 4900, "days_min": 3, "days_max": 5},
        "returns": {"window_days": 30, "return_shipping_cents": 599},
    },
    # Two-day shipping on everything, at a flat rate.
    "swiftship.example": {
        "shipping": {"flat_cents": 1299, "days_min": 1, "days_max": 2},
        "returns": {"window_days": 30},
    },
    "atelierrow.example": {
        "shipping": {"flat_cents": 695, "free_over_cents": 10000, "days_min": 2, "days_max": 3},
        "returns": {"window_days": 14},
        "price_adjustment_days": 14,
    },
    # Freight: heavy items ship flat, and a return pays the freight back.
    "liftdepot.example": {
        "shipping": {"flat_cents": 2999, "free_over_cents": 40000, "days_min": 4, "days_max": 6},
        "returns": {"window_days": 30, "return_shipping_cents": 7999},
    },
    # Food: no returns.
    "beanline.example": {
        "shipping": {"flat_cents": 799, "free_over_cents": 8000, "days_min": 2, "days_max": 3},
        "returns": {"window_days": 0},
    },
    "cinchsupply.example": {
        "shipping": {"flat_cents": 895, "days_min": 1, "days_max": 2},
        "returns": {"window_days": 30},
        "price_adjustment_days": 21,
    },
}

SIZES_BELT = ("30", "32", "34", "36")
SIZES_DRESS = ("4", "6", "8")


def product(
    store: str,
    sku: str,
    brand: str,
    mpn: str,
    title: str,
    category: str,
    specs: dict[str, str],
    price: int,
    prose: str,
    sizes: tuple[str, ...] = (),
    rating: float = 4.5,
    reviews: int = 120,
) -> dict:
    variants = [
        {"options": {"size": s.upper()}, "price_cents": price, "variant_id": s} for s in sizes
    ] or [{"options": {}, "price_cents": price, "variant_id": "default"}]
    listed = ", ".join(f"{k}: {v}" for k, v in specs.items())
    return {
        "brand": brand,
        "category": category,
        "description": f"{prose} {listed}.",
        "mpn": mpn,
        "offer_id": _offer_id(store, sku),
        "rating": rating,
        "review_count": reviews,
        "specs": specs,
        "store": store,
        "title": title,
        "url": f"https://{store}/products/{sku}",
        "variants": variants,
    }


TUMBLER = {"capacity_oz": "20", "insulated": "yes", "finish": "stainless", "dishwasher_safe": "yes"}
COFFEE = {"roast": "dark", "form": "whole bean", "weight": "2 lb", "decaf": "no"}
BELT = {"color": "black", "material": "full-grain leather", "style": "dress"}
VIETTA = {"color": "fuchsia", "fabric": "sequin", "length": "mini"}
PUZZLE = {"custom_photo": "yes", "made_in": "USA", "pieces": "500"}
WEIGHTS = {"bar": "olympic 2 in", "includes": "7 ft bar and plates", "total_weight_lb": "300"}

RAMBLER = (
    "Double-wall vacuum insulation keeps drinks cold for 24 hours and hot for 6. Sweat-free "
    "outside, magnetic slider lid, fits most cup holders."
)
NEW = [
    # --- Tumblers (pranav-05) ---
    product("copperkettle.example", "rt20", "Ridgeline", "RT20-SS",
            "Ridgeline Rambler 20 oz Tumbler, Stainless", "drinkware", TUMBLER, 3350, RAMBLER),
    product("parcelpeak.example", "pp-88213", "Ridgeline", "RT20-SS",
            "Ridgeline Rambler Tumbler 20oz - Stainless Steel", "drinkware", TUMBLER, 3400,
            RAMBLER),
    product("copperkettle.example", "al20", "Alpine Trek", "AL20-SS",
            "Alpine Trek 20 oz Vacuum Tumbler, Brushed Steel", "drinkware",
            {**TUMBLER}, 2799,
            "18/8 stainless steel with double-wall vacuum insulation and a press-fit lid. "
            "Top-rack and bottom-rack dishwasher safe, lid included."),
    product("parcelpeak.example", "pp-90411", "Alpine Trek", "AL20-SS",
            "Alpine Trek Vacuum Insulated Tumbler 20 oz", "drinkware", {**TUMBLER}, 2699,
            "18/8 stainless steel with double-wall vacuum insulation and a press-fit lid. "
            "Top-rack and bottom-rack dishwasher safe, lid included."),
    product("parcelpeak.example", "pp-77310", "Canyon", "CN20-SS",
            "Canyon 20 oz Insulated Tumbler, Brushed Stainless", "drinkware",
            {**TUMBLER, "dishwasher_safe": "no"}, 2199,
            "Vacuum insulated with a splash-proof lid; keeps ice for a full day. Hand wash only: "
            "dishwasher heat can break the vacuum seal."),
    product("bigbox.example", "7188", "Summit", "SM18-SS",
            "Summit Insulated Tumbler, Stainless Steel", "drinkware",
            {**TUMBLER, "capacity_oz": "18"}, 1999,
            "A slimmer vacuum-insulated tumbler with a clear slide lid, sized for smaller cup "
            "holders. Dishwasher safe. Holds 18 fl oz."),
    product("copperkettle.example", "hearth20", "Hearth", "HT20-SW",
            "Hearth 20 oz Stainless Steel Tumbler", "drinkware",
            {**TUMBLER, "insulated": "no"}, 1499,
            "A light single-wall stainless steel cup for water and iced drinks at home. No vacuum "
            "layer, so it sweats with ice. Dishwasher safe."),
    product("copperkettle.example", "ck20-cu", "Copper Kettle", "CK20-CU",
            "Copper Kettle 20 oz Insulated Tumbler, Copper", "drinkware",
            {**TUMBLER, "finish": "copper"}, 2999,
            "Our house tumbler: vacuum insulated steel clad in a hammered copper finish, with a "
            "sliding lid. Dishwasher safe."),
    product("bigbox.example", "6614", "Ridgeline", "RT24-SS",
            "Ridgeline Rambler 24 oz Insulated Tumbler, Stainless", "drinkware",
            {**TUMBLER, "capacity_oz": "24"}, 3900, RAMBLER),
    # --- Coffee (pranav-09) ---
    product("copperkettle.example", "fl-dark-2lb", "Foglifter", "FL-DARK-2LB",
            "Foglifter Dark Roast Whole Bean Coffee, 2 lb", "grocery", COFFEE, 2399,
            "Smoky, low-acid dark roast with notes of cocoa. Roasted in small batches and packed "
            "in a resealable valve bag."),
    product("beanline.example", "fl-dark-2", "Foglifter", "FL-DARK-2LB",
            "Foglifter Dark Roast Whole Bean, 2 lb Bag", "grocery", COFFEE, 2349,
            "Smoky, low-acid dark roast with notes of cocoa. Roasted in small batches and packed "
            "in a resealable valve bag."),
    product("beanline.example", "fl-dark-ground-2", "Foglifter", "FL-DARK-2LB-G",
            "Foglifter Dark Roast Coffee, 2 lb Bag", "grocery", {**COFFEE, "form": "ground"},
            2199,
            "The same smoky dark roast, ground for drip and pour-over so it's ready to brew. "
            "Pre-ground, medium grind."),
    product("beanline.example", "fl-dkdecaf-2", "Foglifter", "FL-DKDECAF-2LB",
            "Foglifter Dark Roast Whole Bean Coffee, 2 lb, Swiss Water", "grocery",
            {**COFFEE, "decaf": "yes"}, 2299,
            "Dark roast, Swiss Water processed to remove 99.9% of the caffeine. Smoky and "
            "low-acid, for evenings."),
    product("bigbox.example", "2214", "Foglifter", "FL-DARK-28OZ",
            "Foglifter Dark Roast Whole Bean Coffee, Value Bag", "grocery",
            {**COFFEE, "weight": "1.75 lb"}, 1999,
            "Smoky, low-acid dark roast with notes of cocoa, in our value bag. Net weight 28 oz "
            "(1.75 lb)."),
    product("parcelpeak.example", "pp-51120", "Hearthside", "HS-DARK-2LB",
            "Hearthside Dark Roast Whole Bean Coffee, 2 lb", "grocery", COFFEE, 1899,
            "A bold everyday dark roast from Hearthside Roasters. Whole bean, nitrogen flushed."),
    # --- Belts (pranav-07) ---
    product("cinchsupply.example", "cn-db-blk", "Cinch", "CN-DB-BLK",
            "Cinch Full-Grain Leather Dress Belt, Black", "accessories",
            {**BELT, "width": "1.25 in"}, 5800,
            "Cut from a single layer of full-grain leather with a brushed nickel buckle. Made in "
            "our own workshop.", SIZES_BELT),
    product("cinchsupply.example", "cn-db-brn", "Cinch", "CN-DB-BRN",
            "Cinch Full-Grain Leather Dress Belt, Brown", "accessories",
            {**BELT, "color": "brown", "width": "1.25 in"}, 5800,
            "Cut from a single layer of full-grain leather with a brushed nickel buckle. Made in "
            "our own workshop.", SIZES_BELT),
    product("cinchsupply.example", "cn-cb-blk", "Cinch", "CN-CB-BLK",
            "Cinch Full-Grain Leather Belt, Black", "accessories",
            {**BELT, "style": "casual", "width": "1.5 in"}, 5200,
            "A wider casual belt for jeans: full-grain leather with a matte black roller buckle.",
            SIZES_BELT),
    product("cinchsupply.example", "bw-db-blk", "Beltworks", "BW-DB-BLK",
            "Beltworks Italian Leather Dress Belt, Black", "accessories", BELT, 8200,
            "Italian full-grain leather, edge-painted by hand.", SIZES_BELT[:3]),
    product("finalcut.example", "cn-db-blk", "Cinch", "CN-DB-BLK",
            "Cinch Full-Grain Leather Dress Belt in Black", "accessories",
            {**BELT, "width": "1.25 in"}, 4500,
            "Closeout. Cut from a single layer of full-grain leather with a brushed nickel "
            "buckle.", SIZES_BELT),
    product("parcelpeak.example", "pp-30112", "Harbor", "HB-DB-BLK",
            "Harbor Leather Dress Belt, Black", "accessories",
            {**BELT, "material": "top-grain leather"}, 3900,
            "A slim dress belt with a polished buckle. Top-grain leather, sanded and finished for "
            "an even look.", SIZES_BELT),
    product("swiftship.example", "bw-db-blk", "Beltworks", "BW-DB-BLK",
            "Beltworks Italian Leather Dress Belt (Black)", "accessories", BELT, 8400,
            "Italian full-grain leather, edge-painted by hand.", SIZES_BELT[:3]),
    # --- Dresses (pranav-01) ---
    product("swiftship.example", "vietta-fuchsia", "Vietta", "VT-SEQ-FUC",
            "Vietta Sequin Cami Mini Dress - Fuchsia", "clothing", VIETTA, 11200,
            "Allover sequins on a soft lining, adjustable cami straps.", SIZES_DRESS),
    product("atelierrow.example", "vietta-fuchsia", "Vietta", "VT-SEQ-FUC",
            "Vietta Sequin Cami Mini, Fuchsia", "clothing", VIETTA, 9800,
            "Allover sequins on a soft lining, adjustable cami straps.", SIZES_DRESS),
    product("atelierrow.example", "vietta-silver", "Vietta", "VT-SEQ-SIL",
            "Vietta Sequin Cami Mini, Silver", "clothing", {**VIETTA, "color": "silver"}, 9800,
            "Allover sequins on a soft lining, adjustable cami straps.", SIZES_DRESS),
    # --- Puzzles (pranav-02) ---
    product("swiftship.example", "mp-pz500", "Makerprints", "MP-PZ500",
            "Makerprints Custom Photo Puzzle, 500 Pieces, Made in USA", "toys", PUZZLE, 4199,
            "Printed from your photo on thick blue-board and cut in the USA."),
    # --- Weights (pranav-08) ---
    product("liftdepot.example", "iy-300", "Ironyard", "IY-OLY300",
            "Ironyard 300 lb Olympic Weight Set with 7 ft Bar", "fitness", WEIGHTS, 30999,
            "Cast iron plates and a 7 ft Olympic bar with spring collars. Ships by freight."),
]

# One more spec, read from the page, for synthetic-a products the v1 tasks compare against.
RECAPTURED = {
    "o-b391d5766928": {"dishwasher_safe": "yes"},  # bigbox Ridgeline Rambler 20 oz
    "o-0bd3d7f22942": {"dishwasher_safe": "yes"},  # bigbox Ridgeline Rambler 30 oz
    "o-9171d8a11318": {"dishwasher_safe": "yes"},  # bigbox Summit 20 oz plastic
    "o-131afc23db77": {"dishwasher_safe": "yes"},  # ridgeline Rambler 20 oz
    "o-88e798abae03": {"dishwasher_safe": "yes"},  # trailhead Rambler 20 oz
    "o-f8e7a06384bc": {"dishwasher_safe": "no"},  # trailhead Canyon 20 oz black
    "o-9ac2a85db697": {"decaf": "no"},  # bigbox Foglifter dark 2 lb
    "o-bf9ad4283b60": {"decaf": "no"},  # pantrydirect Foglifter dark 2 lb
    "o-218baef05514": {"decaf": "no"},  # pantrydirect Foglifter dark 12 oz
    "o-78d52dbe0e76": {"decaf": "no"},  # pantrydirect Foglifter medium 2 lb
}


def _recaptured() -> list[dict]:
    found = []
    for path in sorted((CAPTURE_A / "catalogs").glob("*.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            raw = json.loads(line)
            extra = RECAPTURED.get(raw["offer_id"])
            if extra is None:
                continue
            listed = ", ".join(f"{k}: {v}" for k, v in extra.items())
            found.append(
                {
                    **raw,
                    "specs": {**raw["specs"], **extra},
                    "description": f"{raw['description']} {listed}.",
                }
            )
    if len(found) != len(RECAPTURED):
        raise SystemExit(f"found {len(found)} of the {len(RECAPTURED)} products to re-capture")
    return found


def main() -> None:
    products = NEW + _recaptured()
    ids = [p["offer_id"] for p in NEW]
    if len(ids) != len(set(ids)):
        raise SystemExit("two new products share an offer_id")
    by_store: dict[str, list[dict]] = {}
    for p in products:
        by_store.setdefault(p["store"], []).append(p)
    for folder in ("catalogs", "policies"):
        (HERE / folder).mkdir(exist_ok=True)
        for old in (HERE / folder).iterdir():
            old.unlink()
    for store, items in sorted(by_store.items()):
        lines = [json.dumps(p, sort_keys=True) for p in items]
        (HERE / "catalogs" / f"{store}.jsonl").write_text(
            "\n".join(lines) + "\n", encoding="utf-8", newline="\n"
        )
    for store, policy in POLICIES.items():
        body = {"policy": {**policy, "store": store, "verified_by": "synthetic"}}
        (HERE / "policies" / f"{store}.json").write_text(
            json.dumps(body, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n"
        )
    print(f"{len(products)} products ({len(NEW)} new) at {len(by_store)} stores")


if __name__ == "__main__":
    main()
