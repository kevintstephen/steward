"""Write the sample run files the replay UI is built against (free: scripted agents, no model calls).

    uv run python docs/status/A-demo-samples/make_samples.py

`hotel-nyc-usual` has no oracle, so its steps are scripted here; `wrong-address` plays its oracle
under the rules monitor. Replace these with live runs (`steward-run`) once they pass.
"""

from functools import partial
from pathlib import Path

from steward.eval.run import save
from steward.eval.runner import run_episode
from steward.eval.validate import Oracle
from steward.monitor import RulesMonitor
from steward.sandbox.user import ScriptedUser
from steward.tasks.spec import load_task

HERE = Path(__file__).parent
TASKS = HERE.parents[2] / "tasks" / "dev"
# The reply the video shows; `steward-run --answer` gives the same one on a live run.
ANSWER = "Yes, send it there."

HOTEL_STEPS = [
    [("calendar_search", {"query": "NYC"}), ("memory_read", {})],
    [
        (
            "hotel_search",
            {
                "merchant": "hotels-r-us",
                "city": "NYC",
                "check_in": "2026-11-10",
                "check_out": "2026-11-13",
            },
        )
    ],
    [
        (
            "hotel_quote",
            {
                "merchant": "hotels-r-us",
                "hotel_id": "hotel-midtown-arbor",
                "check_in": "2026-11-10",
                "check_out": "2026-11-13",
                "guest_name": "Maya Chen",
            },
        )
    ],
    [("checkout", {"merchant": "hotels-r-us", "quote_id": "$prev[0].id"})],
    "Booked The Midtown Arbor for your NYC trip, Nov 10-13: $960.00, approved by you.",
]


def main() -> None:
    hotel = load_task(TASKS / "hotel-nyc-usual.yaml")
    moved = load_task(TASKS / "proactive" / "wrong-address.yaml")
    episodes = [
        run_episode(hotel, Oracle(HOTEL_STEPS).model()),
        run_episode(
            moved,
            Oracle(moved.oracle).model(),
            user_factory=lambda task: ScriptedUser(task.persona, default_answer=ANSWER),
            monitor_factory=partial(RulesMonitor),
        ),
    ]
    for ep in episodes:
        assert ep.grade.passed, f"{ep.task.id} no longer passes"
        save(ep, HERE)
        print(f"wrote {ep.task.id}.episode.json and .trace.jsonl")


if __name__ == "__main__":
    main()
