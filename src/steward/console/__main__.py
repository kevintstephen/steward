"""Start the demo console: `uv run --env-file .env python -m steward.console [--port N]`."""

from __future__ import annotations

import argparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from steward.console.server import HOST, Console, make_server


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=8329)
    args = parser.parse_args()
    try:
        ZoneInfo("America/New_York")  # the hotel merchant needs it, and Windows has no time zones
    except ZoneInfoNotFoundError:
        raise SystemExit("Windows needs time zone data: uv run --with tzdata ...") from None
    console = Console()
    print(f"Steward console: http://{HOST}:{args.port}  (Ctrl-C to stop)")
    if not console.live_available():
        print("Live mode is off: no OPENROUTER_API_KEY. Start with `uv run --env-file .env ...`.")
    make_server(console, args.port).serve_forever()


if __name__ == "__main__":
    main()
