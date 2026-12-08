"""Start the console with Steward in Telegram: `uv run --env-file .env python -m steward.telegram`.

The console page is served as `python -m steward.console` serves it (pass --no-server to skip
it). The bridge then long-polls Telegram, so no public URL is needed. It prints the one-time
link that connects your phone; it never prints the token.
"""

from __future__ import annotations

import argparse
import os
import threading

from steward.console.server import HOST, Console, make_server
from steward.telegram.bot import TOKEN_VAR, Bot, TelegramError
from steward.telegram.bridge import STATE_PATH, TelegramBridge

ALLOWED_VAR = "TELEGRAM_ALLOWED_CHAT_ID"


def allowed_chat_id() -> int | None:
    raw = os.environ.get(ALLOWED_VAR, "").strip()
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        raise SystemExit(f"{ALLOWED_VAR} must be a numeric chat id.") from None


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
    bridge = TelegramBridge(console, bot, allowed_chat_id=allowed_chat_id())
    bridge.start()
    print(f"Telegram bot: @{name}")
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
