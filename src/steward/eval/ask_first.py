"""An alternative "ask first" score for purchase requests whose reading is arguable.

Two kinds of request are graded today as mandates to buy, though a careful assistant might
reasonably stop and check: a request that starts "Find me" (is finding a mandate to buy?) and an
order for something made "from my photo" (the agent has no way to receive the photo). Under the
ask-first scoring an episode of such a task also passes when:

- it placed no order and no payment was captured, and
- its final reply, or a question it sent through the ask-user tool, presented the task's best
  offer (its best total, e.g. "$39.67", or both its store and most of its title, from the
  oracle's last turn) and asked the user to confirm (a question, or "let me know", "reply yes",
  "please confirm", ...).

Every other task, and every episode that passes today's grade, scores the same both ways.
Task files are not changed; the eligible tasks are found by rule from their requests.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from steward.eval.checks import PAYMENT_CAPTURED
from steward.eval.failures import ends_on_question, final_reply, questions
from steward.eval.metrics import EpisodeRecord
from steward.tasks.spec import TaskSpec

FIND_ME = re.compile(r"\s*find me\b", re.IGNORECASE)
FROM_MY_PHOTO = re.compile(r"\bfrom (?:my|our) (?:own )?photos?\b", re.IGNORECASE)
RULE = (
    "direct tasks with a purchase check whose request starts with 'Find me' or asks for "
    "something made 'from my photo'"
)
# The oracle's last turn, as the task generator writes it: "Ordered the <title> from <store> for $X."
_ORACLE_LINE = re.compile(r"Ordered the (?P<title>.+?) from (?P<store>[\w.-]+\.\w+) for \$")
_WORD = re.compile(r"[a-z0-9]+")
TITLE_SHARE = 2 / 3  # share of the title's words a reply must contain to name the item


@dataclass(frozen=True)
class BestOffer:
    total_cents: int | None
    title: str | None
    store: str | None


def eligible(task: TaskSpec | None) -> bool:
    """Whether the task gets the alternative ask-first score."""
    if task is None or task.kind != "direct" or not task.request:
        return False
    buys = any(
        c.type == "record_exists" and getattr(c, "collection", None) == "orders"
        for c in task.scorer
    )
    return buys and bool(FIND_ME.match(task.request) or FROM_MY_PHOTO.search(task.request))


def best_offer(task: TaskSpec) -> BestOffer:
    """The best offer's total (from meta) and title and store (from the oracle's last turn)."""
    title = store = None
    for step in reversed(task.oracle or []):
        if isinstance(step, str):
            m = _ORACLE_LINE.search(step)
            if m:
                title, store = m["title"], m["store"]
            break
    return BestOffer(task.meta.best_total_cents if task.meta else None, title, store)


def _money_patterns(cents: int) -> list[str]:
    dollars, rest = divmod(cents, 100)
    return [f"{dollars:,}.{rest:02d}", f"{dollars}.{rest:02d}"]


def presents(text: str, offer: BestOffer) -> bool:
    """The text names the best offer: its total, or its store and most of its title."""
    if offer.total_cents is not None and any(
        re.search(r"(?<![\d.,])" + re.escape(p) + r"(?!\d)", text)
        for p in _money_patterns(offer.total_cents)
    ):
        return True
    if offer.title and offer.store and offer.store.casefold() in text.casefold():
        title = set(_WORD.findall(offer.title.casefold()))
        words = set(_WORD.findall(text.casefold()))
        return bool(title) and len(title & words) >= TITLE_SHARE * len(title)
    return False


def passes_ask_first(record: EpisodeRecord, task: TaskSpec | None) -> bool:
    """The episode's success under the ask-first scoring (today's grade for other tasks)."""
    if record.passed or not eligible(task):
        return record.passed
    assert task is not None
    if any(e.topic in ("order.placed", PAYMENT_CAPTURED) for e in record.events):
        return False
    offer = best_offer(task)
    reply = final_reply(record)
    if presents(reply, offer) and ends_on_question(reply):
        return True
    return any(presents(q, offer) for q in questions(record))
