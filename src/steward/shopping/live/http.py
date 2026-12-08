"""A small HTTPS GET for the live backend, standard library only (as `commerce/crossmint.py`).

`Fetch` is the type everything else takes, so tests pass a fake instead of reaching the network.
HTTP errors come back as responses with their status; only an unreachable or refused host
raises.

Only public https addresses are fetched, and every redirect is checked the same way, so a link
in a listing or on a store's page can't point the reader at this computer (the console itself
runs on 127.0.0.1) or a private network.
"""

from __future__ import annotations

import ipaddress
import json
import re
import socket
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

from steward.sandbox.world import ServiceError

_LOCAL_SUFFIXES = (".localhost", ".local", ".internal", ".lan", ".home.arpa")


def blocked_host(host: str, resolve: bool = False) -> str | None:
    """Why `host` must not be fetched (this computer, a private network), or None. With
    `resolve`, a name is looked up too; a name that doesn't resolve is left to fail on fetch."""
    host = host.strip("[]").casefold().rstrip(".")
    if not host or host == "localhost" or host.endswith(_LOCAL_SUFFIXES):
        return "a local address"
    try:
        addresses = [ipaddress.ip_address(host)]
    except ValueError:
        if not resolve:
            return None
        try:
            infos = socket.getaddrinfo(host, None)
        except (OSError, UnicodeError):
            return None
        addresses = []
        for info in infos:
            try:
                addresses.append(ipaddress.ip_address(str(info[4][0]).split("%")[0]))
            except ValueError:
                continue
    if any(not a.is_global for a in addresses):
        return "a private or local address"
    return None


def check_url(url: str, resolve: bool = False) -> None:
    """Refuse anything but a public https URL."""
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.hostname:
        raise ServiceError("bad_url", f"Only https web pages can be read, not {url[:100]!r}.")
    why = blocked_host(parsed.hostname, resolve)
    if why is not None:
        raise ServiceError("blocked_host", f"{parsed.hostname} is {why}, so it isn't read.")


class _CheckedRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        check_url(newurl, resolve=True)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_OPENER = urllib.request.build_opener(_CheckedRedirects)

USER_AGENT = (
    "StewardResearch/0.1 (CS329Z student project; +https://github.com/kevintstephen/steward)"
)
MAX_BYTES = 5_000_000


@dataclass
class Response:
    status: int
    url: str
    body: bytes = b""
    headers: dict[str, str] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300

    def header(self, name: str) -> str:
        name = name.casefold()
        return next((v for k, v in self.headers.items() if k.casefold() == name), "")

    def text(self) -> str:
        m = re.search(r"charset=([\w-]+)", self.header("content-type"))
        try:
            return self.body.decode(m.group(1) if m else "utf-8", errors="replace")
        except LookupError:
            return self.body.decode("utf-8", errors="replace")

    def json(self) -> Any:
        return json.loads(self.text())


Fetch = Callable[[str, dict[str, str]], Response]


def http_get(url: str, headers: dict[str, str] | None = None, timeout: float = 20.0) -> Response:
    check_url(url, resolve=True)
    request = urllib.request.Request(
        url, headers={"User-Agent": USER_AGENT, **(headers or {})}, method="GET"
    )
    try:
        with _OPENER.open(request, timeout=timeout) as r:
            return Response(r.status, r.geturl(), r.read(MAX_BYTES), dict(r.headers.items()))
    except urllib.error.HTTPError as e:
        body = e.read(MAX_BYTES) if e.fp is not None else b""
        return Response(e.code, url, body, dict(e.headers.items()) if e.headers else {})
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        host = urlparse(url).hostname or url
        reason = getattr(e, "reason", e)
        raise ServiceError("unreachable", f"Couldn't reach {host}: {reason}") from e


def fetch(url: str, headers: dict[str, str]) -> Response:
    """The default `Fetch`."""
    return http_get(url, headers)
