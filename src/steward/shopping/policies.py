"""Store policies for captures: read them, look at them, and check them (S4).

    python -m steward.shopping.policies read data/captures/<id> [...] --id <new-id> [--dry-run]
    python -m steward.shopping.policies show data/captures/<id>
    python -m steward.shopping.policies verify data/captures/<id> --by <your name> [--store <domain>]

`read` makes a policies-only capture: the policy of every store with a page in the captures given,
written to `data/captures/<new-id>/policies/`. Build the index from both, oldest first, and the newer
policies win: `python -m steward.shopping.index build data/captures/<id> data/captures/<new-id> ...`.
(The capture command's `--policies` does the same while capturing.)

`verify` shows each unchecked policy beside the quotes it was read from and asks you to confirm or
fix it; a confirmed policy gets `verified_by`. Tasks plant answers only at stores whose policy a
person checked (docs/shopping-design.md §8.7).
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from steward.agent.model import Model
from steward.sandbox.world import ServiceError
from steward.shopping.capture import DEFAULT_OUT, RecordingFetch, _git_commit, save_policy
from steward.shopping.live.models import price_cents
from steward.shopping.live.pages import PageReader
from steward.shopping.live.policies import FIELDS, PolicyReader, StoreTerms
from steward.shopping.models import StorePolicy


def stores_in(captures: Sequence[Path]) -> dict[str, tuple[str, bool]]:
    """Every store with a page in these captures: domain to (https base, read through Shopify)."""
    stores: dict[str, tuple[str, bool]] = {}
    for capture in captures:
        for path in sorted((capture / "pages").glob("*.json")):
            product = json.loads(path.read_text(encoding="utf-8")).get("product") or {}
            url, store = str(product.get("url") or ""), str(product.get("store") or "")
            if not url.startswith("https://") or not store:
                continue
            base = "/".join(url.split("/")[:3])
            shopify = (product.get("source") or {}).get("extracted_by") == "shopify_json"
            old = stores.get(store)
            stores[store] = (base, shopify or (old[1] if old else False))
    return stores


def verified_in(captures: Sequence[Path]) -> set[str]:
    done = set()
    for capture in captures:
        for path in (capture / "policies").glob("*.json"):
            policy = json.loads(path.read_text(encoding="utf-8")).get("policy") or {}
            if policy.get("verified_by"):
                done.add(str(policy.get("store")))
    return done


def read_policies(
    captures: Sequence[Path],
    out: Path,
    reader: PolicyReader,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    say: Callable[[str], None] = print,
) -> dict[str, Any]:
    """A policies-only capture at `out` for the stores in `captures` (skipping checked ones)."""
    (out / "policies").mkdir(parents=True, exist_ok=True)
    path = out / "manifest.json"
    manifest: dict[str, Any] = (
        json.loads(path.read_text(encoding="utf-8"))
        if path.exists()
        else {
            "id": out.name,
            "kind": "policies",
            "created_at": clock().isoformat(),
            "from": [c.name for c in captures],
            "git_commit": _git_commit(),
            "policies": {},
        }
    )
    skip = verified_in(captures)
    for store, (base, shopify) in sorted(stores_in(captures).items()):
        if store in skip or manifest["policies"].get(store) == "read":
            continue
        try:
            terms = reader.read(base, store, shopify)
        except ServiceError as e:
            manifest["policies"][store] = e.code
            say(f"  {store}: {e.code}")
            continue
        save_policy(out, store, terms, reader.raw)
        manifest["policies"][store] = "read"
        say(f"  {store}: read, {len(terms.unknown)} fields not stated")
        manifest["updated_at"] = clock().isoformat()
        _write(path, manifest)
    manifest["updated_at"] = clock().isoformat()
    _write(path, manifest)
    return manifest


# --- Looking and checking ------------------------------------------------------------------------


def describe(terms: StoreTerms) -> list[str]:
    """One line per field: its value, and the quote behind it or that it's a default."""
    data = terms.policy.model_dump()
    rows = []
    for name in FIELDS:
        section, _, field = name.rpartition(".")
        value = data[section][field] if section else data[field]
        if name.endswith("_cents") and isinstance(value, int):
            value = f"${value / 100:,.2f}"
        why = "not stated: default" if name in terms.unknown else terms.quotes.get(name, "")
        rows.append(f"  {name:<30} {value!s:<12} {why}")
    return rows


def show(capture: Path, say: Callable[[str], None] = print) -> None:
    for path in sorted((capture / "policies").glob("*.json")):
        terms = StoreTerms.model_validate_json(path.read_text(encoding="utf-8"))
        p = terms.policy
        check = f"checked by {p.verified_by}" if p.verified_by else "not checked"
        say(
            f"{p.store}: {p.returns.window_days}-day returns, "
            f"free shipping over {_money(p.shipping.free_over_cents)}, {check}, "
            f"{len(terms.unknown)} fields not stated"
        )


def verify(
    capture: Path,
    by: str,
    store: str | None = None,
    ask: Callable[[str], str] = input,
    say: Callable[[str], None] = print,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> int:
    """Walk through unchecked policies. Returns how many were confirmed."""
    confirmed = 0
    for path in sorted((capture / "policies").glob("*.json")):
        terms = StoreTerms.model_validate_json(path.read_text(encoding="utf-8"))
        if store is not None and terms.policy.store != store:
            continue
        if terms.policy.verified_by and store is None:
            continue
        while True:
            say(f"\n{terms.policy.store}")
            for source in terms.sources:
                say(f"  from {source.url}")
            for row in describe(terms):
                say(row)
            for note in terms.notes:
                say(f"  note: {note}")
            choice = ask("Correct? [y]es, [e]dit, [s]kip, [q]uit: ").strip().casefold()[:1]
            if choice == "q":
                return confirmed
            if choice == "s":
                break
            if choice == "e":
                terms = edit(terms, ask, say, by)
                continue
            if choice == "y":
                terms.policy.verified_by = by
                terms.verified_at = clock()
                path.write_text(json.dumps(terms.model_dump(mode="json"), indent=1) + "\n")
                confirmed += 1
                break
    return confirmed


def edit(
    terms: StoreTerms, ask: Callable[[str], str], say: Callable[[str], None], by: str
) -> StoreTerms:
    """Change fields as `name=value` (dollars for amounts, like $5.95), until a blank line."""
    data = terms.policy.model_dump()
    while True:
        line = ask("  field=value (blank to finish): ").strip()
        if not line:
            break
        name, sep, raw = line.partition("=")
        name, raw = name.strip(), raw.strip()
        if not sep or name not in FIELDS:
            say(f"  Fields: {', '.join(FIELDS)}")
            continue
        value: Any
        if name.endswith("_cents"):
            value = None if raw.casefold() in ("none", "null", "") else price_cents(raw)
        else:
            try:
                value = json.loads(raw)
            except ValueError:
                value = raw
        section, _, field = name.rpartition(".")
        target = data[section] if section else data
        old = target[field]
        target[field] = value
        try:
            StorePolicy.model_validate(data)
        except ValidationError as e:
            target[field] = old
            say(f"  Not valid: {e.errors()[0]['msg']}")
            continue
        terms.unknown = [u for u in terms.unknown if u != name]
        terms.quotes[name] = f"set by {by}"
    terms.policy = StorePolicy.model_validate(data)
    return terms


def _money(cents: int | None) -> str:
    return "never" if cents is None else f"${cents / 100:,.2f}"


def _write(path: Path, data: Any) -> None:
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8")
    tmp.replace(path)


# --- Command line --------------------------------------------------------------------------------


def main(argv: Sequence[str] | None = None, model: Model | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m steward.shopping.policies")
    sub = parser.add_subparsers(dest="command", required=True)
    r = sub.add_parser("read", help="Read the stores' policies into a new capture")
    r.add_argument("captures", nargs="+", type=Path)
    r.add_argument("--id", required=True)
    r.add_argument("--out-root", type=Path, default=DEFAULT_OUT)
    r.add_argument("--dry-run", action="store_true", help="List the stores; read nothing")
    s = sub.add_parser("show", help="One line per store policy in a capture")
    s.add_argument("capture", type=Path)
    v = sub.add_parser("verify", help="Confirm or fix each policy against its quotes")
    v.add_argument("capture", type=Path)
    v.add_argument("--by", required=True, help="Your name, recorded on what you confirm")
    v.add_argument("--store", help="Only this store (also re-checks a checked one)")
    args = parser.parse_args(argv)

    if args.command == "show":
        show(args.capture)
        return 0
    if args.command == "verify":
        n = verify(args.capture, args.by, args.store)
        print(f"\nConfirmed {n}.")
        return 0
    stores = stores_in(args.captures)
    skip = verified_in(args.captures)
    todo = sorted(s for s in stores if s not in skip)
    print(f"{len(todo)} stores to read ({len(skip)} already checked), one model call each.")
    if args.dry_run:
        print("\n".join(f"  {s}" for s in todo))
        return 0
    if model is None:
        from steward.eval.claude import MissingKeyError, claude_model

        try:
            model = claude_model()
        except MissingKeyError as e:
            parser.error(str(e))
    reader = PolicyReader(PageReader(fetch=RecordingFetch()), model)
    out = args.out_root / args.id
    manifest = read_policies(args.captures, out, reader)
    read = sum(v == "read" for v in manifest["policies"].values())
    print(
        f"Read {read} of {len(manifest['policies'])} policies into {out}. Check them with: "
        f"python -m steward.shopping.policies verify {out} --by <your name>"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
