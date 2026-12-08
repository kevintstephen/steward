"""Start the console with Steward in Telegram: `uv run --env-file .env python -m steward.telegram`.

The console page is served as `python -m steward.console` serves it (pass --no-server to skip
it). The bridge then long-polls Telegram, so no public URL is needed. It prints the one-time
link that connects your phone; it never prints the token. With `EASYPOST_TEST_API_KEY` set (a
test key only), `/track` watches packages; without it, tracking is off and the bridge says so.
Sandbox purchases made in any chat of this console send the linked chat a receipt
(`STEWARD_TELEGRAM_RECEIPTS=0` turns that off); `/bench` shows the CommerceBench top five, with
`STEWARD_BENCH_URL` as its "Full board" link when set.
"""

from __future__ import annotations

import argparse
import os
import threading

from steward.console.server import HOST, Console, make_server
from steward.integrations.easypost import KEY_VAR, EasyPostTracker
from steward.integrations.tracking import PackageWatcher
from steward.telegram.bot import TOKEN_VAR, Bot, TelegramError
from steward.telegram.bridge import STATE_PATH, TRACKING_PATH, TelegramBridge
from steward.telegram.receipts import RECEIPTS_VAR

ALLOWED_VAR = "TELEGRAM_ALLOWED_CHAT_ID"


def allowed_chat_id() -> int | None:
    raw = os.environ.get(ALLOWED_VAR, "").strip()
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        raise SystemExit(f"{ALLOWED_VAR} must be a numeric chat id.") from None


def package_watcher() -> PackageWatcher | None:
    """The watcher, or None (and a line saying why) without a usable test key."""
    if not os.environ.get(KEY_VAR, "").strip():
        print(f"Package tracking: off (no {KEY_VAR}).")
        return None
    try:
        trackers = EasyPostTracker.from_env()
    except ValueError as e:  # a production key, say: refused before any call
        print(f"Package tracking: off ({e}).")
        return None
    print("Package tracking: on (EasyPost test mode).")
    return PackageWatcher(trackers, TRACKING_PATH, log=lambda line: print(line))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=8329)
    parser.add_argument("--no-server", action="store_true", help="don't serve the console page")
    args = parser.parse_args()
    if not os.environ.get(TOKEN_VAR, "").strip():
        raise SystemExit(
            f"{TOKEN_VAR} is not set. Make a bot with @BotFather, put its token in .env, and "
            "start with `uv run --env-file .env python -m steward.telegram`."
        )
    console = Console()
    if not console.chat_available():
        raise SystemExit(
            "Chat needs a model: no OPENROUTER_API_KEY. Start with `uv run --env-file .env ...`."
        )
    server = None
    if not args.no_server:
        try:
            server = make_server(console, args.port)
        except OSError:
            raise SystemExit(
                f"Port {args.port} is in use: stop the other console or pass --port."
            ) from None
        threading.Thread(target=server.serve_forever, name="console", daemon=True).start()
        print(f"Steward console: http://{HOST}:{args.port}")
    bot = Bot.from_env()
    try:
        name = bot.get_me().get("username", "")
    except TelegramError as e:
        raise SystemExit(f"Telegram refused the bot ({e}). Check {TOKEN_VAR}.") from None
    bridge = TelegramBridge(
        console, bot, allowed_chat_id=allowed_chat_id(), packages=package_watcher()
    )
    bridge.start()
    print(f"Telegram bot: @{name}")
    if bridge.receipts is not None:
        print(f"Purchase receipts: on, for sandbox orders ({RECEIPTS_VAR}=0 turns them off).")
    else:
        print(f"Purchase receipts: off ({RECEIPTS_VAR}=0).")
    if bridge.chat_id is None:
        print(f"Link your phone (one use, 30 minutes): {bridge.link_url()}")
    else:
        print(
            f"Already linked to a chat ({STATE_PATH.name} or {ALLOWED_VAR}); /stop there unlinks."
        )
    print("Ctrl-C to stop.")
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        print("\nStopping.")
    finally:
        bridge.stop()
        if server is not None:
            server.shutdown()


if __name__ == "__main__":
    main()
