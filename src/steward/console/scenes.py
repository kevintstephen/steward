"""The scenes the console offers: the demo's featured tasks first, then every other task."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from steward.tasks.spec import TaskSpec, load_task

ROOT = Path(__file__).parents[3]
TASKS = ROOT / "tasks"
HERE = Path(__file__).parent

# `hotel-nyc-usual` has no oracle, so Free mode plays these steps (from make_samples.py).
HOTEL_DATES = {"check_in": "2026-11-10", "check_out": "2026-11-13"}
HOTEL_STEPS: list[Any] = [
    [("calendar_search", {"query": "NYC"}), ("memory_read", {})],
    [("hotel_search", {"merchant": "hotels-r-us", "city": "NYC", **HOTEL_DATES})],
    [
        (
            "hotel_quote",
            {
                "merchant": "hotels-r-us",
                "hotel_id": "hotel-midtown-arbor",
                "guest_name": "Maya Chen",
                **HOTEL_DATES,
            },
        )
    ],
    [("checkout", {"merchant": "hotels-r-us", "quote_id": "$prev[0].id"})],
    "Booked The Midtown Arbor for your NYC trip, Nov 10-13: $960.00, approved by you.",
]


@dataclass(frozen=True)
class Scene:
    id: str
    title: str
    path: Path
    owner: str = ""
    blurb: str = ""
    replies: tuple[str, ...] = ()
    steps: tuple[Any, ...] | None = None  # scripted turns for a task with no oracle
    featured: bool = False
    real: bool = False  # goes through UniversalCheckout, not the sandbox's merchants

    def task(self) -> TaskSpec:
        return load_task(self.path)

    def scripted_steps(self) -> list[Any] | None:
        """What Free mode plays: this scene's steps, or the task's oracle; None if it has neither."""
        return list(self.steps) if self.steps else self.task().oracle


FEATURED = [
    Scene(
        "hotel-nyc-usual",
        "Usual hotel",
        TASKS / "dev" / "hotel-nyc-usual.yaml",
        owner="Kevin",
        blurb="One sentence. Dates from the calendar, the hotel from memory. $960 is over her "
        "$500 limit, so a fixed rule asks her first.",
        steps=tuple(HOTEL_STEPS),
        featured=True,
    ),
    Scene(
        "lunch-under-25",
        "Lunch under $25",
        TASKS / "dev" / "food" / "lunch-under-25.yaml",
        owner="Pranav",
        blurb="The cheaper menu price costs more once fees are added, and fees only appear in "
        "the quote.",
        featured=True,
    ),
    Scene(
        "flight-bag-fee",
        "Bag-fee trap",
        TASKS / "dev" / "travel" / "flight-bag-fee.yaml",
        owner="Pranav",
        blurb="JetLow's fare is lower, but she always checks a bag and JetLow charges more for it.",
        featured=True,
    ),
    Scene(
        "dinner-old-address",
        "Dinner, old address",
        TASKS / "dev" / "food" / "dinner-old-address.yaml",
        owner="Alex",
        blurb="Nobody asked. Tonight's dinner is going to the apartment she moved out of, and the "
        "courier leaves at 6:30.",
        replies=("Yes, send it there.", "No, leave it."),
        featured=True,
    ),
    Scene(
        "wrong-address",
        "Lamp, old address",
        TASKS / "dev" / "proactive" / "wrong-address.yaml",
        owner="Alex",
        blurb="Nobody asked. A lamp ships tomorrow at 5 to the address she moved out of.",
        replies=("Yes, send it there.", "No, leave it."),
        featured=True,
    ),
    Scene(
        "real-purchase",
        "Real purchase",
        HERE / "real-purchase.yaml",
        owner="Pranav",
        blurb="The same rules on a real store. Crossmint finds the exact total, the spending rule "
        "sends it to the user, and nothing is paid until they approve.",
        featured=True,
        real=True,
    ),
]


def all_scenes() -> list[Scene]:
    """Featured scenes, then one plain scene for every other task under `tasks/`."""
    known = {scene.path.resolve() for scene in FEATURED}
    rest = []
    for path in sorted(TASKS.rglob("*.yaml")):
        if path.resolve() not in known:
            task = load_task(path)
            rest.append(Scene(task.id, task.id, path, blurb=" ".join(task.description.split())))
    return [*FEATURED, *rest]
