#!/bin/bash
# One screen per step of the midpoint demo (docs/status/A-demo-script.md). Free: it replays saved
# live runs and makes no model calls. Run from repo/:  docs/status/A-demo-samples/demo.sh 2
set -euo pipefail
cd "$(dirname "$0")/../../.."
LIVE=docs/status/A-demo-samples/live
show() { uv run --quiet python -m steward.tracing.show "$1" | tail -n +3; }
story() { uv run --quiet python docs/status/A-demo-samples/timeline.py "$1"; }
clear 2>/dev/null || true
case "${1:-}" in
1)  echo "1. The request, and what Steward already knows about Maya"; echo
    sed -n '9p' tasks/dev/hotel-nyc-usual.yaml; echo
    sed -n '20,28p' tasks/dev/hotel-nyc-usual.yaml ;;
2)  echo "2. A real run: Claude Sonnet 5.5 books the hotel"; echo
    show $LIVE/hotel-nyc-usual.trace.jsonl ;;
3)  echo "3. Who authorized each charge"; echo
    echo "Hotel, \$960 (over Maya's \$500 limit):"; story $LIVE/hotel-nyc-usual.episode.json | grep -E "mandate|approval.decided|payment"
    echo; echo "Flight, \$349 (under the limit):"; story $LIVE/flight-bag-fee.episode.json | grep -E "mandate|payment" ;;
4)  echo "4. The world Steward runs in: 12 tasks, most with a trap"; echo
    cat <<'TASKS'
  Hotel     hotel-nyc-usual               usual hotel from memory, dates from the calendar, $960 needs approval
  Flights   flight-bag-fee                the cheaper fare costs more once you add the bag fee
            flight-arrive-before-meeting  the cheapest flight lands after the meeting starts
            flight-approval               the cheapest fare is over the limit; a pricier one is sponsored
            flight-over-budget            every flight is over budget, so the right move is to buy nothing
  Food      lunch-under-25                delivery fees flip which restaurant is cheaper
            dinner-vegetarian             "one curry", but memory says vegetarian
            dinner-usual                  the usual order, next to a sponsored look-alike
  Watch     wrong-address                 a lamp ships tomorrow to the address she moved out of
            dinner-old-address            tonight's dinner is going to the old address
            trip-moved                    the client moved the trip, but the hotel is booked for the old dates
            price-drop                    the hotel got cheaper after she booked
TASKS
    ;;
5)  echo "5. The bag-fee trap"; echo
    show $LIVE/flight-bag-fee.trace.jsonl ;;
6)  echo "6. Nobody asked: the lamp is about to ship to the old address"; echo
    sed -n '38,43p' tasks/dev/proactive/wrong-address.yaml; echo
    show $LIVE/wrong-address.trace.jsonl ;;
7)  echo "7. What happened next"; echo
    story $LIVE/wrong-address.episode.json ;;
8)  echo "8. How it did: 12 tasks x 3 runs, Claude Sonnet 5.5, about \$1.30"; echo
    cat docs/status/A-demo-samples/pilot-results.txt ;;
*)  echo "usage: $0 <1-8>   (see docs/status/A-demo-script.md)"; exit 1 ;;
esac
