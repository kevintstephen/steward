"""The few Telegram Bot API methods the bridge uses, over the standard library's urllib.

The token (`TELEGRAM_BOT_TOKEN`) goes only into the request URL. It is never logged, never in a
`repr`, and never in an error: a failed call says which method failed and its HTTP status. Text
is sent in HTML parse mode, so callers pass it through `escape` first.
"""

from __future__ import annotations

import hashlib
import hmac
import html
import json
import os
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any

TOKEN_VAR = "TELEGRAM_BOT_TOKEN"
API = "https://api.telegram.org"
POLL_TIMEOUT = 25  # seconds Telegram holds a getUpdates call open
CALL_TIMEOUT = 15.0
MAX_TEXT = 4000  # Telegram's limit is 4,096 characters a message

Buttons = list[list[dict[str, str]]]


class TelegramError(Exception):
    """A failed Bot API call. Its message names the method and the status only."""

    def __init__(self, method: str, status: int | None, why: str = "", description: str = ""):
        self.method, self.status = method, status
        # Telegram's own words ("message is not modified"), for callers to inspect; not printed.
        self.description = description
        super().__init__(f"telegram {method}: " + (f"HTTP {status}" if status else why))


def escape(text: str) -> str:
    return html.escape(text, quote=False)


class Bot:
    """A Bot API client. Tests use a fake with the same methods; `urlopen` is injectable."""

    def __init__(self, token: str, urlopen: Callable[..., Any] = urllib.request.urlopen) -> None:
        if not token:
            raise ValueError(f"{TOKEN_VAR} is empty")
        self.__token = token
        self._urlopen = urlopen

    @classmethod
    def from_env(cls) -> Bot:
        token = os.environ.get(TOKEN_VAR, "").strip()
        if not token:
            raise ValueError(f"{TOKEN_VAR} is not set")
        return cls(token)

    def __repr__(self) -> str:
        return "Bot(token=<hidden>)"

    def secret(self, purpose: bytes) -> bytes:
        """A key derived from the token, for signing button data; the token itself stays here."""
        return hmac.new(self.__token.encode(), purpose, hashlib.sha256).digest()

    def call(
        self, method: str, params: dict[str, Any] | None = None, wait: float = CALL_TIMEOUT
    ) -> Any:
        """One Bot API method; `wait` is the socket timeout in seconds."""
        request = urllib.request.Request(
            f"{API}/bot{self.__token}/{method}",
            data=json.dumps(params or {}).encode(),
            headers={"Content-Type": "application/json"},
        )
        try:
            with self._urlopen(request, timeout=wait) as response:
                data = json.loads(response.read())
        except urllib.error.HTTPError as e:
            raise TelegramError(method, e.code, description=self._description(e)) from None
        except (urllib.error.URLError, OSError) as e:
            # URLError's reason can be another exception; its type is enough to say what happened.
            reason = getattr(e, "reason", e)
            raise TelegramError(method, None, f"network error ({type(reason).__name__})") from None
        except ValueError:
            raise TelegramError(method, None, "the reply wasn't JSON") from None
        if not isinstance(data, dict) or not data.get("ok"):
            raise TelegramError(method, None, "not ok", self._scrub(str(data)[:200]))
        return data.get("result")

    def _description(self, e: urllib.error.HTTPError) -> str:
        try:
            body = json.loads(e.read())
            return self._scrub(str(body.get("description", ""))[:200])
        except Exception:  # noqa: BLE001 - only a hint for the caller
            return ""

    def _scrub(self, text: str) -> str:
        return text.replace(self.__token, "<token>")

    # --- Methods ------------------------------------------------------------------------------

    def get_me(self) -> dict[str, Any]:
        return self.call("getMe") or {}

    def get_updates(self, offset: int, timeout: int = POLL_TIMEOUT) -> list[dict[str, Any]]:
        """Long polling: waits up to `timeout` seconds for updates from `offset` on."""
        params = {
            "offset": offset,
            "timeout": timeout,
            "allowed_updates": ["message", "callback_query"],
        }
        # The socket waits longer than Telegram holds the call open.
        result = self.call("getUpdates", params, wait=timeout + 10)
        return [u for u in result or [] if isinstance(u, dict)]

    def send_message(self, chat_id: int, text: str, buttons: Buttons | None = None) -> int:
        params: dict[str, Any] = {
            "chat_id": chat_id,
            "text": text[:MAX_TEXT],
            "parse_mode": "HTML",
            "link_preview_options": {"is_disabled": True},
        }
        if buttons:
            params["reply_markup"] = {"inline_keyboard": buttons}
        result = self.call("sendMessage", params)
        return int((result or {}).get("message_id", 0))

    def edit_message_text(
        self, chat_id: int, message_id: int, text: str, buttons: Buttons | None = None
    ) -> None:
        """Replace a message's text; with no buttons given, its buttons are removed."""
        params = {
            "chat_id": chat_id,
            "message_id": message_id,
            "text": text[:MAX_TEXT],
            "parse_mode": "HTML",
            "link_preview_options": {"is_disabled": True},
            "reply_markup": {"inline_keyboard": buttons or []},
        }
        self.call("editMessageText", params)

    def answer_callback_query(self, callback_id: str, text: str = "") -> None:
        self.call("answerCallbackQuery", {"callback_query_id": callback_id, "text": text[:200]})

    def send_chat_action(self, chat_id: int, action: str = "typing") -> None:
        self.call("sendChatAction", {"chat_id": chat_id, "action": action})

    def delete_webhook(self) -> None:
        """Long polling only works with no webhook set."""
        self.call("deleteWebhook", {"drop_pending_updates": False})

    def set_my_commands(self, commands: list[tuple[str, str]]) -> None:
        listed = [{"command": c, "description": d} for c, d in commands]
        self.call("setMyCommands", {"commands": listed})
