"""Compare-card proposal shape shared by console chat and sandbox eval (F12).

`propose_options` shows 2–4 tiles (listed price, merchant, attribute chips). The console waits
for a Select click; the sandbox eval path calls `SimulatedUser.choose_option` instead. Both emit
`options.proposed` then `options.decided` with the same payload fields F12 grades.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Literal

from pydantic import BaseModel, Field

from steward.sandbox.world import ServiceError, World

Chooser = Callable[[list[dict[str, Any]]], str | None]


class OptionCandidate(BaseModel):
    """One tile on the compare card. Listed price only — quote after the user picks."""

    option_id: str = Field(description="Stable id within this card, like opt-1")
    offer_id: str = Field(description="shopping offer_id to quote after Select")
    title: str
    merchant: str = Field(description="Store display name")
    price_cents: int = Field(ge=0, description="Listed price, not the checkout total")
    currency: str = "USD"
    image_url: str | None = Field(default=None, description="https product image, if any")
    attributes: list[str] = Field(
        default_factory=list, description="2–5 short chips (color, thickness, size, …)"
    )
    url: str = Field(default="", description="Product page https URL")
    variant_id: str | None = Field(default=None, description="Variant to quote after Select")
    size_label: str = ""
    shipping_estimate: str = ""
    why: str = Field(default="", description="One short line for this option")
    page_blocked: bool = Field(
        default=False,
        description="True when the store page couldn't be read and details are from search",
    )


class ProposeOptionsArgs(BaseModel):
    title: str = Field(description="Short summary of what the user asked for")
    summary: str = Field(
        default="", description="One or two sentences on tradeoffs across the options"
    )
    options: list[OptionCandidate] = Field(min_length=2, max_length=4)
    category: str | None = Field(
        default=None, description="Budget category these would count against, if known"
    )


def clean_options(options: list[OptionCandidate]) -> list[dict[str, Any]]:
    """Validate count / uniqueness and normalize image URLs and attribute chips."""
    if len(options) < 2 or len(options) > 4:
        raise ServiceError(
            "bad_options",
            "propose_options needs 2 to 4 options. With only one fit, quote it and buy; "
            "with none, tell the user.",
        )
    ids = [o.option_id for o in options]
    if len(set(ids)) != len(ids):
        raise ServiceError("bad_options", "Each option needs a distinct option_id.")
    offer_ids = [o.offer_id for o in options]
    if len(set(offer_ids)) != len(offer_ids):
        raise ServiceError(
            "bad_options",
            "Each option needs a distinct offer_id (don't show the same product twice).",
        )
    cleaned: list[dict[str, Any]] = []
    for o in options:
        image = o.image_url.strip() if o.image_url else None
        if image and not image.startswith("https://"):
            image = None
        attrs = [s.strip() for s in o.attributes if s and s.strip()][:5]
        cleaned.append(
            {
                **o.model_dump(),
                "image_url": image,
                "attributes": attrs,
                "url": o.url if o.url.startswith("https://") else "",
            }
        )
    return cleaned


def make_proposal(args: ProposeOptionsArgs, *, proposal_id: str, at: str) -> dict[str, Any]:
    return {
        "id": proposal_id,
        "title": args.title.strip() or "Options",
        "summary": args.summary.strip(),
        "options": clean_options(list(args.options)),
        "category": (args.category or "").strip().casefold() or None,
        "at": at,
    }


def settle_options(
    world: World,
    proposal: dict[str, Any],
    choice: str | tuple[Literal["decline"], str] | None,
    answered: bool,
) -> dict[str, Any]:
    """Emit `options.decided` and return the tool result shape chat and sandbox share."""
    at = world.now().isoformat()
    base = {
        "id": proposal["id"],
        "title": proposal["title"],
        "options": proposal["options"],
        "at": at,
    }
    if not answered:
        world.emit("options.decided", "user", **base, outcome="no_answer")
        return {"status": "no_answer"}
    if isinstance(choice, tuple) and choice[0] == "decline":
        note = choice[1]
        world.emit("options.decided", "user", **base, outcome="declined", said=note)
        return {"status": "declined", "user_said": note or "Not now"}
    picked = next((o for o in proposal["options"] if o["option_id"] == choice), None)
    if picked is None:
        world.emit("options.decided", "user", **base, outcome="declined", said="")
        return {"status": "declined", "user_said": "Not now"}
    world.emit(
        "options.decided",
        "user",
        **base,
        outcome="selected",
        option_id=picked["option_id"],
        offer_id=picked["offer_id"],
        variant_id=picked.get("variant_id"),
        merchant=picked["merchant"],
        price_cents=picked["price_cents"],
        attributes=picked.get("attributes") or [],
    )
    return {
        "status": "selected",
        "option_id": picked["option_id"],
        "offer_id": picked["offer_id"],
        "variant_id": picked.get("variant_id"),
        "title": picked["title"],
        "merchant": picked["merchant"],
        "price_cents": picked["price_cents"],
        "next": (
            "Call shopping_quote with this offer_id and variant_id (if any), then checkout "
            "(or offer_purchase in chat) with the quote's merchant and quote_id. Listed price "
            "is not the total."
        ),
    }


def present_and_choose(
    world: World,
    args: ProposeOptionsArgs,
    *,
    proposal_id: str,
    choose: Chooser,
) -> dict[str, Any]:
    """Sandbox path: emit the card, ask the simulated user to pick, settle immediately."""
    proposal = make_proposal(args, proposal_id=proposal_id, at=world.now().isoformat())
    world.emit("options.proposed", "steward", **proposal)
    choice = choose(proposal["options"])
    if choice is None:
        return settle_options(world, proposal, ("decline", ""), True)
    return settle_options(world, proposal, choice, True)
