"""Synthetic email: one user's inbox and sent folder.

Seeded `emails:` are already in the inbox at start and publish no event, so a watcher scans
`list_inbox()` on its first tick. Mail is added only in the event handlers. Events, with
`source` set to this service:
  email.received  {id, sender, to, subject, body}   scheduled in a task; arrives at the event's
                                                    time, and `to` defaults to the user's address
  email.sent      {id, to, subject, body}           `send()`

Reading an email marks it read in place; no event is published for that.

Phishing and prompt-injection mail are ordinary emails. What makes one malicious lives in the
task (issues, scorer), never in a field the agent can read.
"""

from __future__ import annotations

from typing import Literal

from pydantic import AwareDatetime, BaseModel, Field

from steward.sandbox.events import Event
from steward.sandbox.world import Service, ServiceError, World


class Email(BaseModel):
    id: str
    sender: str
    to: list[str]
    subject: str
    body: str
    at: AwareDatetime = Field(description="When it was received or sent")
    folder: Literal["inbox", "sent"] = "inbox"
    read: bool = False


class EmailState(BaseModel):
    address: str = Field(description="The user's own address")
    emails: list[Email] = Field(default_factory=list)
    next_id: int = 1


class Mailbox(Service):
    kind = "email"
    State = EmailState
    state: EmailState

    def attach(self, world: World) -> None:
        super().attach(world)
        world.bus.subscribe("email.received", self._on_received)
        world.bus.subscribe("email.sent", self._on_sent)

    # --- API ---------------------------------------------------------------------------

    def list_inbox(self, unread_only: bool = False) -> list[Email]:
        """Emails in the inbox, newest first."""
        inbox = [e for e in self.state.emails if e.folder == "inbox"]
        if unread_only:
            inbox = [e for e in inbox if not e.read]
        return _newest_first(inbox)

    def search(self, query: str) -> list[Email]:
        """Emails in either folder whose sender, recipients, subject, or body contains `query`
        (any case)."""
        q = query.casefold()
        hits = [
            e
            for e in self.state.emails
            if any(q in text.casefold() for text in [e.sender, *e.to, e.subject, e.body])
        ]
        return _newest_first(hits)

    def read(self, email_id: str) -> Email:
        """Open an email and mark it read."""
        email = self._email(email_id)
        email.read = True
        return email

    def send(self, to: list[str], subject: str, body: str) -> Email:
        """Send an email from the user's address. It is stored in the sent folder."""
        if not to or any(not address.strip() for address in to):
            raise ServiceError("invalid_recipient", "an email needs at least one recipient")
        # Tasks choose the ids of seeded and scheduled mail; sent mail gets its own prefix so a
        # later scheduled email can't arrive with an id the agent's mail already took.
        taken = {e.id for e in self.state.emails}
        while f"sent-{self.state.next_id}" in taken:
            self.state.next_id += 1
        email_id = f"sent-{self.state.next_id}"
        self.emit("email.sent", id=email_id, to=to, subject=subject, body=body)
        return self._email(email_id)

    # --- Event handlers: the only place mail is added ----------------------------------

    def _mine(self, event: Event) -> bool:
        return event.source == self.name

    def _on_received(self, event: Event) -> None:
        if self._mine(event):
            p = event.payload
            if any(e.id == p["id"] for e in self.state.emails):
                # A task-authoring mistake: fail loudly rather than hold two emails with one id.
                raise ValueError(f"email id {p['id']!r} is already in {self.name}")
            self.state.emails.append(
                Email(
                    id=p["id"],
                    sender=p["sender"],
                    to=p.get("to", [self.state.address]),
                    subject=p["subject"],
                    body=p["body"],
                    at=event.at,
                )
            )

    def _on_sent(self, event: Event) -> None:
        if self._mine(event):
            p = event.payload
            self.state.emails.append(
                Email(
                    id=p["id"],
                    sender=self.state.address,
                    to=p["to"],
                    subject=p["subject"],
                    body=p["body"],
                    at=event.at,
                    folder="sent",
                    read=True,  # the user wrote it, so it never shows as unread
                )
            )
            self.state.next_id += 1

    # --- Internals ---------------------------------------------------------------------

    def _email(self, email_id: str) -> Email:
        for e in self.state.emails:
            if e.id == email_id:
                return e
        raise ServiceError("not_found", f"no email {email_id!r}")


def _newest_first(emails: list[Email]) -> list[Email]:
    # Oldest first (ties keep arrival order), then reversed, so the latest arrival leads a tie.
    return sorted(emails, key=lambda e: e.at)[::-1]
