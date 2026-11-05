"""Print a run's user-visible story from its episode file, one event per line (free, no model calls).

    uv run python docs/status/A-demo-samples/timeline.py runs/<time>/wrong-address.episode.json

Shows monitor alerts, messages to and from the user, spending decisions and approvals, and
booking and order changes, with simulated times. The trace printer shows the agent's steps;
this shows what happened in the world, including events after the agent finished (shipping).
"""

import json
import sys
from pathlib import Path

SHOWN = (
    "monitor.trigger",
    "message.to_user",
    "message.from_user",
    "mandate.decision",
    "approval.requested",
    "approval.decided",
    "payment.captured",
    "booking.confirmed",
    "booking.cancelled",
    "order.address_changed",
    "order.shipped",
)


def line(event: dict) -> str:
    p = event["payload"]
    if event["topic"] == "monitor.trigger":
        what = f"{p['rule']} -> {p['action']}: {p['text']}"
    elif event["topic"].startswith("message."):
        what = p["text"]
    elif event["topic"] == "mandate.decision":
        what = f"{p['decision']} ${p['amount_cents'] / 100:,.2f} at {p['merchant']} ({p['reason']})"
    elif "ship_to" in p:
        what = f"{p.get('order_id')} -> {p['ship_to']['line1']}, {p['ship_to']['city']}"
    else:
        what = ", ".join(f"{k}={v}" for k, v in p.items() if not isinstance(v, (dict, list)))
    return f"{event['at'][5:16].replace('T', ' ')}  {event['topic']:<22} {what}"


def main() -> None:
    episode = json.loads(Path(sys.argv[1]).read_text())
    for event in episode["events"]:
        if event["topic"] in SHOWN:
            print(line(event)[:160])
    print(f"\n{'PASS' if episode['passed'] else 'FAIL'} {episode['task_id']}")


if __name__ == "__main__":
    main()
