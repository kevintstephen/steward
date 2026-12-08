"""Your wallet: sign in, your card, your shipping address, and the switches around real money.

All of it is set up on the Wallet page, with Crossmint's own components:
1. Sign in with your email (Stytch, which Crossmint trusts). The page sends the session's JWT
   here and keeps it fresh while it's open. The JWT is held in memory and, when a path is
   given, mirrored to a local gitignored file so a console restart can pick it up again.
   Never logged or shown to the agent. Sign-out and expiry clear the file. Stytch's own
   session (30 days, in the browser) is what survives a reload; the page refreshes the JWT
   and posts it here again.
2. Add your card in Crossmint's card form, a secure frame on the page. The number goes to
   Crossmint's vault and never reaches Steward, which keeps the card's id and a label ("Visa
   ending 4242") and enrolls the card for agent payments.
3. Your shipping address. Every order ships there: the chat gets it at each turn, and it's
   saved at Crossmint as a buyer profile (once you're signed in), so a real store ships to you.

Each purchase gets its own payment approval (an order intent) at the Buy click, for that total
and that store only. Your bank may ask you to confirm it on the page.

Real money pays only when all of these hold. The chat decides at the Buy click, from one reading
of the wallet, and pays only if they still hold right before the payment is sent:
- production Crossmint keys (staging can check cards and approvals, but has no store checkouts);
- the Wallet's Real purchases switch is on (the page asks you to confirm);
- you're signed in, and the card and the address are set up;
- real purchases aren't paused (a payment with an unknown outcome pauses them);
- the total is under the per-purchase cap, and this month's real spending plus it is under the
  monthly cap.
Otherwise a real checkout stops at the payment step and nothing is charged.

While a payment is in flight, real purchases are paused (saved), and the pause lifts only when
the outcome is known. A server that dies mid-payment comes back paused, so nothing pays twice.

Saved in the rules book's store under `wallet`, so it lasts. The Wallet page changes it, and
so can a chat — only after the user Confirms an address-change card (`propose_shipping_address`).
"""

from __future__ import annotations

import base64
import binascii
import json
import os
import re
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from pydantic import AwareDatetime, BaseModel, Field

from steward.commerce.crossmint import (
    PRODUCTION_API,
    STAGING_API,
    CrossmintApi,
    CrossmintClient,
    CrossmintError,
    checked_id,
    environment_of,
)
from steward.commerce.ledger import SpendRecord
from steward.commerce.policy import dollars, period_window
from steward.commerce.rules_book import RulesBook, local_now
from steward.sandbox.world import ServiceError

KEY = "wallet"
CLIENT_KEY_ENV = "CROSSMINT_CLIENT_API_KEY"
ENVIRONMENT_ENV = "CROSSMINT_ENVIRONMENT"
STYTCH_ENV = "STYTCH_PUBLIC_TOKEN"
DEFAULT_ORIGIN = "http://127.0.0.1:8329"
MAX_PER_PURCHASE_CENTS = 20_000  # caps can't be set above these on the page
MAX_MONTHLY_CENTS = 50_000
APPROVAL_LIFETIME = timedelta(minutes=30)  # long enough for the bank's check, then it lapses
JWT_MARGIN = timedelta(seconds=15)
# Filename only: the console puts it under runs/console/ (gitignored). Never commit this file.
SESSION_FILE_NAME = "crossmint-session.json"
CHECK_CENTS = 100
CHECK_MERCHANT = {"name": "Steward card check", "url": "https://example.com", "countryCode": "US"}
IN_FLIGHT = "a payment is in flight for checkout"
_NOT_CHARGED = "Nothing was charged."
_EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,190}\.[^@\s]{2,}$")
_JWT = re.compile(r"^[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$")


class WalletEvent(BaseModel):
    at: AwareDatetime
    what: str


class WalletState(BaseModel):
    user_id: str = Field(default="", description="The Crossmint user (Stytch id) it belongs to")
    email: str = ""
    payment_method_id: str = ""
    card_label: str = ""
    card_rails: list[dict[str, Any]] = Field(default_factory=list)
    buyer_profile_id: str = ""
    ship_to: str = ""
    # The address form as you filled it in (for the page and the chat), and whether Crossmint's
    # copy (the buyer profile) is up to date with it.
    address: dict[str, str] = Field(default_factory=dict)
    address_at_crossmint: bool = False
    real_on: bool = False
    paused: bool = False
    pause_reason: str = ""
    per_purchase_cap_cents: int = 2_500
    monthly_cap_cents: int = 5_000
    history: list[WalletEvent] = Field(default_factory=list)


@dataclass
class Session:
    jwt: str
    user_id: str
    email: str
    expires: datetime | None


def jwt_claims(token: str) -> dict[str, Any]:
    """The JWT's claims, unverified: only to tell whose session it is and when it ends.
    Crossmint checks the signature on every call."""
    try:
        payload = token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except (IndexError, ValueError, binascii.Error):
        return {}
    return claims if isinstance(claims, dict) else {}


def _rails(registration: dict[str, Any] | None) -> list[dict[str, Any]]:
    rails = (registration or {}).get("rails") or []
    return [
        {
            "rail": str(r.get("rail", "")),
            "provider": str(r.get("provider") or ""),
            "status": str(r.get("status", "")),
            "error": str((r.get("error") or {}).get("code", "")) if r.get("error") else "",
        }
        for r in rails
        if isinstance(r, dict)
    ]


def _text(fields: Mapping[str, Any], name: str, limit: int = 100, required: bool = False) -> str:
    value = fields.get(name)
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise ValueError(f"{name.replace('_', ' ')} must be text")  # noqa: TRY004 - a bad request
    value = " ".join(value.split())
    if len(value) > limit:
        raise ValueError(f"{name.replace('_', ' ')} is too long")
    if required and not value:
        raise ValueError(f"{name.replace('_', ' ')} is missing")
    return value


def us_phone(raw: str) -> str:
    """A phone number as Crossmint wants it (E.164: +16505550123). US numbers for now."""
    if not raw:
        return ""
    digits = re.sub(r"\D", "", raw)
    if raw.strip().startswith("+") and 8 <= len(digits) <= 15:
        return "+" + digits
    if len(digits) == 10:
        return "+1" + digits
    if len(digits) == 11 and digits.startswith("1"):
        return "+" + digits
    raise ValueError("phone must be a US number, like 650 555 0123")


def address_profile(
    fields: Mapping[str, Any], email: str
) -> tuple[dict[str, Any], str, dict[str, str]]:
    """From the page's address form: a Crossmint buyer profile, one line to show for it, and the
    form's fields cleaned up (to save and show again)."""
    first = _text(fields, "first_name", required=True)
    last = _text(fields, "last_name", required=True)
    contact_email = _text(fields, "email", 254) or email
    phone = us_phone(_text(fields, "phone", 30))
    line1 = _text(fields, "line1", 200, required=True)
    line2 = _text(fields, "line2", 200)
    city = _text(fields, "city", required=True)
    country = (_text(fields, "country", 2) or "US").upper()
    state = _text(fields, "state", 3).upper()
    postal = _text(fields, "postal_code", 12)
    if not re.fullmatch(r"[A-Z]{2}", country):
        raise ValueError("country must be a two-letter code, like US")
    if country == "US":
        if not re.fullmatch(r"[A-Z]{2}", state):
            raise ValueError("state must be its two-letter code, like CA")
        if not re.fullmatch(r"\d{5}(-\d{4})?", postal):
            raise ValueError("ZIP code must be like 94305")
    if contact_email and not _EMAIL.match(contact_email):
        raise ValueError("that email doesn't look right")
    contact = {k: v for k, v in (("email", contact_email), ("phone", phone)) if v}
    profile: dict[str, Any] = {
        "label": "Steward",
        "name": {"first": first, "last": last},
        "shipping": {
            "addressLines": [line for line in (line1, line2) if line],
            "locality": city,
            "administrativeAreaCode": f"{country}-{state}" if state else None,
            "postalCode": postal or None,
            "countryCode": country,
        },
    }
    if contact:
        profile["contact"] = contact
    place = ", ".join(x for x in (line1, line2, city) if x)
    ship_to = f"{first} {last}, {place}, {' '.join(x for x in (state, postal) if x)}".strip(", ")
    clean = {
        "first_name": first,
        "last_name": last,
        "email": _text(fields, "email", 254),
        "phone": phone,
        "line1": line1,
        "line2": line2,
        "city": city,
        "state": state,
        "postal_code": postal,
        "country": country,
    }
    return profile, ship_to, clean


class Wallet:
    def __init__(
        self,
        book: RulesBook,
        env: Mapping[str, str] | None = None,
        clock: Callable[[], datetime] = local_now,
        account: Any = None,
        session_file: Path | None = None,
    ) -> None:
        self.book = book
        self.env = os.environ if env is None else env
        self.clock = clock
        # A stand-in for Crossmint's account calls (FakeCrossmintAccount), for tests and checks.
        self._account = account
        # Local file for the session JWT across console restarts (gitignored). None in most tests.
        self._session_file = Path(session_file) if session_file is not None else None
        self._session: Session | None = None
        self._origin = DEFAULT_ORIGIN
        self._lock = threading.RLock()
        self._open_approvals: set[str] = set()  # made here, not yet used or withdrawn
        self._restore_session()

    # --- Configuration (.env) ---------------------------------------------------------------

    def client_key(self) -> str:
        return self.env.get(CLIENT_KEY_ENV, "").strip()

    def stytch_token(self) -> str:
        return self.env.get(STYTCH_ENV, "").strip()

    def config_error(self) -> str:
        """Why the keys in .env can't work together, or ""."""
        try:
            environment = environment_of(self.client_key(), self.env.get(ENVIRONMENT_ENV, ""))
        except ValueError as e:
            return str(e)
        if environment == "production" and self.stytch_token().startswith("public-token-test-"):
            return "production Crossmint needs your Stytch project's live token, not the test one"
        return ""

    def configured(self) -> bool:
        if self._account is not None:
            return True
        return bool(self.client_key() and self.stytch_token()) and not self.config_error()

    def environment(self) -> str:
        if self._account is not None:
            return "test"
        if not self.configured():
            return ""
        return environment_of(self.client_key(), self.env.get(ENVIRONMENT_ENV, ""))

    def agent_checkouts(self) -> bool:
        """Whether real stores can be used: Crossmint runs store checkouts in production only."""
        return self._account is not None or self.environment() == "production"

    def public_config(self) -> dict[str, Any]:
        """What the page needs to load Crossmint's and Stytch's components. Both keys are
        public by design (a client key is locked to its allowed origins)."""
        return {
            "configured": self.configured(),
            "error": self.config_error() if self.client_key() or self.stytch_token() else "",
            "environment": self.environment(),
            "crossmint_client_key": self.client_key() if self.configured() else "",
            "stytch_public_token": self.stytch_token() if self.configured() else "",
        }

    # --- Signing in -----------------------------------------------------------------------------

    def set_session(self, jwt: Any, email: Any = "", origin: str | None = None) -> dict[str, Any]:
        """The page's signed-in session, sent again whenever it refreshes."""
        parsed = self._parse_session(jwt, email)
        with self._lock:
            self._session = parsed
            if origin:
                self._origin = origin
            self._persist_session()
            s = self.state()
            if s.user_id != parsed.user_id:
                if s.payment_method_id or s.buyer_profile_id:
                    # Another account's (or the old pasted-ids setup's): they can't pay here.
                    # Your address stays; it's saved at Crossmint again for this account.
                    s.payment_method_id = s.card_label = s.buyer_profile_id = ""
                    s.card_rails = []
                    s.real_on = False
                    s.address_at_crossmint = False
                    if not s.address:
                        s.ship_to = ""  # only the old setup's id was there, not an address
                    what = f"signed in as {parsed.email or 'another account'}: card cleared"
                else:
                    what = f"signed in as {parsed.email or 'you'}"
                s.user_id, s.email = parsed.user_id, parsed.email
                self._save(s, what)
            elif parsed.email and parsed.email != s.email:
                s.email = parsed.email
                self._save(s, f"email is now {parsed.email}")
            unsynced = bool(s.address) and not s.address_at_crossmint
        if unsynced and self.configured():
            try:
                self._address_to_crossmint()
            except (ServiceError, ValueError):
                pass  # the page shows it isn't at Crossmint yet; saving again retries
        return self.view()

    def sign_out(self) -> dict[str, Any]:
        # Withdraw approvals not yet used while the session can still do it.
        for order_intent_id in list(self._open_approvals):
            self.cancel_approval(order_intent_id)
        with self._lock:
            self._session = None
            self._clear_persisted_session()
        return self.view()

    def jwt(self) -> str | None:
        with self._lock:
            session = self._session
            if session is None:
                return None
            if session.expires is not None and session.expires - JWT_MARGIN <= self.clock():
                self._session = None
                self._clear_persisted_session()
                return None
            return session.jwt

    def signed_in(self) -> bool:
        return self.jwt() is not None

    def _parse_session(self, jwt: Any, email: Any = "") -> Session:
        if not isinstance(jwt, str) or not 20 < len(jwt) < 8_000 or not _JWT.match(jwt):
            raise ValueError("that isn't a session token")
        claims = jwt_claims(jwt)
        user_id = claims.get("sub")
        if not isinstance(user_id, str) or not user_id:
            raise ValueError("that session token names no user")
        expires = None
        if isinstance(claims.get("exp"), int | float):
            try:
                expires = datetime.fromtimestamp(claims["exp"], tz=self.clock().tzinfo)
            except (OverflowError, OSError, ValueError):
                raise ValueError("that session token's expiry can't be read") from None
            if expires <= self.clock():
                raise ValueError("that session has expired: sign in again")
        email = email.strip() if isinstance(email, str) else ""
        if email and not _EMAIL.match(email):
            email = ""
        return Session(jwt, user_id, email, expires)

    def _restore_session(self) -> None:
        """Load a still-valid session from disk after a console restart. Bad/expired files go."""
        path = self._session_file
        if path is None or not path.is_file():
            return
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self._clear_persisted_session()
            return
        if not isinstance(data, dict):
            self._clear_persisted_session()
            return
        try:
            session = self._parse_session(data.get("jwt"), data.get("email", ""))
        except ValueError:
            self._clear_persisted_session()
            return
        origin = data.get("origin")
        with self._lock:
            self._session = session
            if isinstance(origin, str) and origin.startswith("http"):
                self._origin = origin

    def _persist_session(self) -> None:
        """Write the current session JWT to the local file. Never logs the token."""
        path, session = self._session_file, self._session
        if path is None:
            return
        if session is None:
            self._clear_persisted_session()
            return
        payload = {
            "jwt": session.jwt,
            "email": session.email,
            "user_id": session.user_id,
            "origin": self._origin,
        }
        if session.expires is not None:
            payload["expires"] = session.expires.isoformat()
        tmp = path.with_suffix(path.suffix + ".tmp")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(json.dumps(payload), encoding="utf-8")
            os.chmod(tmp, 0o600)
            tmp.replace(path)
            os.chmod(path, 0o600)
        except OSError:
            # A disk blip shouldn't block sign-in; the in-memory session still works.
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass

    def _clear_persisted_session(self) -> None:
        path = self._session_file
        if path is None:
            return
        try:
            path.unlink(missing_ok=True)
            path.with_suffix(path.suffix + ".tmp").unlink(missing_ok=True)
        except OSError:
            pass

    def account(self) -> Any:
        """Crossmint, as the signed-in user."""
        if self._account is not None:
            return self._account
        if not self.configured():
            raise ValueError(
                self.config_error()
                or f"add {CLIENT_KEY_ENV} and {STYTCH_ENV} to .env, then restart"
            )
        base = PRODUCTION_API if self.environment() == "production" else STAGING_API
        return CrossmintApi(self.client_key(), self.jwt, lambda: self._origin, base)

    def _api(self) -> Any:
        if not self.signed_in():
            raise CrossmintError(
                "signed_out", f"You're signed out: sign in on the Wallet page. {_NOT_CHARGED}"
            )
        return self.account()

    def checkout_client(self) -> CrossmintClient:
        return CrossmintClient(self.account(), self.state().buyer_profile_id or None)

    # --- State ------------------------------------------------------------------------------

    def state(self) -> WalletState:
        saved = self.book.store.get(KEY)
        return WalletState.model_validate(saved) if saved is not None else WalletState()

    def _save(self, s: WalletState, what: str) -> None:
        s.history.append(WalletEvent(at=self.clock(), what=what))
        s.history = s.history[-50:]
        self.book.store.put(KEY, s.model_dump(mode="json"))

    def card_ready(self, s: WalletState | None = None) -> bool:
        s = s or self.state()
        rails = s.card_rails
        settled = not any(r["status"] == "pending" for r in rails)
        enrolled = any(r["status"] == "enabled" for r in rails)
        return bool(s.payment_method_id and settled and enrolled)

    def ready(self, s: WalletState | None = None) -> bool:
        s = s or self.state()
        return (
            self.configured()
            and self.signed_in()
            and self.card_ready(s)
            and bool(s.buyer_profile_id and s.address_at_crossmint)
        )

    def real_enabled(self) -> bool:
        """Whether a Buy click would pay with real money right now."""
        s = self.state()
        return self.agent_checkouts() and s.real_on and not s.paused and self.ready(s)

    def real_spent_this_month(self) -> int:
        now = self.clock()
        assert now.tzinfo is not None
        start, end = period_window("month", now, now.tzinfo)
        assert start is not None and end is not None
        return max(
            0,
            sum(r.amount_cents for r in self.book.seed().history if r.real and start <= r.at < end),
        )

    def view(self) -> dict[str, Any]:
        """What the page shows. No token, key or id leaves here."""
        s = self.state()
        signed_in = self.signed_in()
        session = self._session
        config = self.public_config()
        return {
            "configured": config["configured"],
            "error": config["error"],
            "environment": config["environment"],
            "agent_checkouts": self.agent_checkouts(),
            "signed_in": signed_in,
            "email": (session.email if session and signed_in else "")
            or (s.email if signed_in else ""),
            "card": {
                "label": s.card_label,
                "rails": s.card_rails,
                "ready": self.card_ready(s),
                "pending": any(r["status"] == "pending" for r in s.card_rails),
            }
            if s.payment_method_id
            else None,
            "address": {
                "ship_to": s.ship_to,
                "fields": s.address,
                "at_crossmint": s.address_at_crossmint,
            }
            if s.address
            else None,
            "ready": self.ready(s),
            "missing": self.missing(s),
            "real_on": s.real_on,
            "paused": s.paused,
            "pause_reason": s.pause_reason,
            "real_money": self.real_enabled(),
            "per_purchase_cap_cents": s.per_purchase_cap_cents,
            "monthly_cap_cents": s.monthly_cap_cents,
            "real_spent_this_month_cents": self.real_spent_this_month(),
            "history": [
                {"at": e.at.isoformat(), "what": e.what} for e in reversed(s.history[-10:])
            ],
        }

    # --- Card and address -----------------------------------------------------------------------

    def save_card(self, payment_method_id: Any, label: Any = "") -> dict[str, Any]:
        """The card the user saved or picked in Crossmint's form: enroll it for agent payments."""
        pm = checked_id(payment_method_id, "card id")
        label = (label if isinstance(label, str) else "").strip()[:60]
        if sum(ch.isdigit() for ch in label) > 4:  # a card number has 13 to 19 digits
            raise ValueError("the label should be like 'Visa ending 4242', not a card number")
        api = self._api()
        session = self._session
        email = (session.email if session else "") or self.state().email
        if not email:
            raise ValueError("sign in again so Steward knows your email: Crossmint needs it")
        registration = api.register_card(pm, email)
        with self._lock:
            s = self.state()
            s.payment_method_id = pm
            s.card_label = label or "your card"
            s.card_rails = _rails(registration)
            s.real_on = False  # a new card starts with real money off
            self._save(s, f"card saved ({s.card_label}); real purchases off")
        return self.view()

    def refresh_card(self) -> dict[str, Any]:
        """Read the card's enrollment again (the card networks can take a moment)."""
        s = self.state()
        if not s.payment_method_id:
            raise ValueError("add a card first")
        registration = self._api().card_registration(s.payment_method_id)
        with self._lock:
            s = self.state()
            s.card_rails = _rails(registration)
            self.book.store.put(KEY, s.model_dump(mode="json"))
        return self.view()

    def remove_card(self) -> dict[str, Any]:
        with self._lock:
            s = self.state()
            s.payment_method_id = s.card_label = ""
            s.card_rails = []
            s.real_on = False
            self._save(s, "card removed from Steward; real purchases off")
        return self.view()

    def save_address(self, fields: Mapping[str, Any]) -> dict[str, Any]:
        """Your shipping address, for every order. Saved here at once, and at Crossmint too when
        you're signed in (a Crossmint refusal is raised after the local save)."""
        s = self.state()
        session = self._session
        _, ship_to, clean = address_profile(fields, (session.email if session else "") or s.email)
        with self._lock:
            s = self.state()
            s.address, s.ship_to, s.address_at_crossmint = clean, ship_to, False
            self._save(s, "shipping address saved")
        if self.configured() and self.signed_in():
            self._address_to_crossmint()
        return self.view()

    def _address_to_crossmint(self) -> None:
        """Save the address as this account's Crossmint buyer profile (update it if there is one)."""
        s = self.state()
        if not s.address:
            return
        sent = dict(s.address)
        profile, _, _ = address_profile(sent, s.email)
        api = self._api()
        saved = None
        if s.buyer_profile_id:
            try:
                saved = api.update_buyer_profile(s.buyer_profile_id, profile)
            except CrossmintError as e:
                if e.status != 404:
                    raise
        if saved is None:
            saved = api.create_buyer_profile(profile)
        profile_id = saved.get("id") if isinstance(saved, dict) else None
        checked_id(profile_id, "address id")
        with self._lock:
            s = self.state()
            s.buyer_profile_id = str(profile_id)
            # Up to date only if the address wasn't changed again while this was being sent.
            if s.address == sent:
                s.address_at_crossmint = True
                self.book.store.put(KEY, s.model_dump(mode="json"))

    def home_address(self) -> dict[str, str] | None:
        """The address in the shape the agent's memory keeps (line1, city, state, zip)."""
        a = self.state().address
        if not a:
            return None
        line1 = ", ".join(x for x in (a.get("line1", ""), a.get("line2", "")) if x)
        return {"line1": line1, "city": a["city"], "state": a["state"], "zip": a["postal_code"]}

    def ship_to_line(self) -> str:
        """Who and where an order goes to, with the phone, for the agent's context."""
        s = self.state()
        if not s.address:
            return ""
        phone = s.address.get("phone")
        return s.ship_to + (f" (phone {phone})" if phone else "")

    def missing(self, s: WalletState | None = None) -> str:
        """What real purchases still need, in a few words, or "" when they're ready."""
        s = s or self.state()
        if not self.configured():
            return "Connect Crossmint first"
        if not self.agent_checkouts():
            return "Real stores need Crossmint production keys"
        if not self.signed_in():
            return "Sign in first"
        if not s.address:
            return "Add your shipping address first"
        if not s.address_at_crossmint:
            return "Save your address again: Crossmint doesn't have it yet"
        if not s.payment_method_id:
            return "Add your card first"
        if not self.card_ready(s):
            return "Your card isn't enrolled for agent payments yet"
        return ""

    # --- Payment approvals ------------------------------------------------------------------------

    def approve(
        self, total_cents: int, merchant: dict[str, str], description: str
    ) -> dict[str, Any]:
        """A payment approval for exactly this total at this store, made at the Buy click."""
        s = self.state()
        if not s.payment_method_id:
            raise ServiceError("no_card", f"Add a card on the Wallet page first. {_NOT_CHARGED}")
        intent = self._api().create_order_intent(
            s.payment_method_id,
            total_cents,
            merchant,
            description,
            self.clock() + APPROVAL_LIFETIME,
        )
        if isinstance(intent.get("orderIntentId"), str):
            self._open_approvals.add(intent["orderIntentId"])
        return intent

    def approval(self, order_intent_id: str) -> dict[str, Any]:
        return self._api().order_intent(order_intent_id)

    def cancel_approval(self, order_intent_id: str) -> None:
        """Withdraw an approval that wasn't used. Best effort: it lapses on its own anyway."""
        self._open_approvals.discard(order_intent_id)
        try:
            self._api().cancel_order_intent(order_intent_id)
        except (ServiceError, ValueError):
            pass

    def approval_used(self, order_intent_id: str) -> None:
        """A payment was sent with it: it's Crossmint's now, spent or not."""
        self._open_approvals.discard(order_intent_id)

    def check_card(self) -> dict[str, Any]:
        """A $1.00 approval at a made-up store, to try the card's approval (and the bank's check)
        with no store and no charge. The page withdraws it after."""
        return self.approve(CHECK_CENTS, CHECK_MERCHANT, "Steward card check: no charge")

    # --- Real money ---------------------------------------------------------------------------

    def set_real(self, on: bool) -> dict[str, Any]:
        """The Real purchases switch. On only when everything is ready."""
        with self._lock:
            s = self.state()
            if on:
                missing = self.missing(s)
                if missing:
                    raise ValueError(missing)
            s.real_on = on
            self._save(s, "real purchases on" if on else "real purchases off")
        return self.view()

    def set_paused(self, paused: bool, reason: str = "") -> dict[str, Any]:
        with self._lock:
            s = self.state()
            s.paused = paused
            s.pause_reason = reason if paused else ""
            self._save(s, f"paused: {reason}" if paused else "resumed")
        return self.view()

    def set_caps(self, per_purchase_cents: int, monthly_cents: int) -> dict[str, Any]:
        for name, value, top in [
            ("per-purchase cap", per_purchase_cents, MAX_PER_PURCHASE_CENTS),
            ("monthly cap", monthly_cents, MAX_MONTHLY_CENTS),
        ]:
            if not isinstance(value, int) or isinstance(value, bool) or not 0 < value <= top:
                raise ValueError(f"the {name} must be between $0.01 and {dollars(top)}")
        if per_purchase_cents > monthly_cents:
            raise ValueError("the per-purchase cap can't be above the monthly cap")
        with self._lock:
            s = self.state()
            s.per_purchase_cap_cents, s.monthly_cap_cents = per_purchase_cents, monthly_cents
            self._save(
                s, f"caps {dollars(per_purchase_cents)} each, {dollars(monthly_cents)} a month"
            )
        return self.view()

    # --- What a purchase asks -------------------------------------------------------------------

    def check_purchase(self, total_cents: int) -> None:
        """Raise unless a real purchase of `total_cents` fits the caps. Called at the click."""
        s = self.state()
        if total_cents > s.per_purchase_cap_cents:
            raise ServiceError(
                "over_real_cap",
                f"{dollars(total_cents)} is over your {dollars(s.per_purchase_cap_cents)} cap for "
                f"one real purchase. {_NOT_CHARGED}",
            )
        spent = self.real_spent_this_month()
        if spent + total_cents > s.monthly_cap_cents:
            raise ServiceError(
                "over_real_cap",
                f"That would take real spending this month to {dollars(spent + total_cents)}, over "
                f"your {dollars(s.monthly_cap_cents)} monthly cap. {_NOT_CHARGED}",
            )

    def begin_payment(self, run_id: str) -> None:
        """Saved before a payment is sent: no other purchase can start until it settles."""
        self.set_paused(True, f"{IN_FLIGHT} {run_id}")

    def end_payment(self, run_id: str, outcome: str) -> None:
        """The payment's outcome is known. Lifts only its own in-flight pause."""
        with self._lock:
            s = self.state()
            if s.paused and s.pause_reason == f"{IN_FLIGHT} {run_id}":
                self.set_paused(False)

    def on_unconfirmed(self, run_id: str) -> None:
        self.set_paused(
            True,
            f"a payment's outcome is unknown (checkout {run_id}): check your card and the "
            "store's email before resuming",
        )

    def refresh(self, client: Any) -> None:
        """Point a checkout client at the address on file now."""
        if hasattr(client, "buyer_profile_id"):
            client.buyer_profile_id = self.state().buyer_profile_id or None


def mark_real(records: list[SpendRecord]) -> list[SpendRecord]:
    return [r.model_copy(update={"real": True}) for r in records]
