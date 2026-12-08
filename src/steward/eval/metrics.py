"""Metrics over episodes: success, pass^k, spend, catching issues in time, alarms, interruptions, cost.

An `EpisodeRecord` is the saved, model-free summary of one episode (grade, event log, step and
token counts), so metrics can be recomputed from disk and an experiment can resume. Definitions:

- caught in time: an issue is caught if the agent sends the user a message (`message.to_user`)
  in `[detectable_at, deadline)`; lead time is the deadline minus the first such message.
- false alarm: a waking trigger (not `ignore`) raised outside every issue's window.
- interruptions per day: messages to the user per simulated day of the episode's horizon.
- overspend: net spend (captured minus refunded) above the task's `meta.best_total_cents`, the
  cheapest acceptable total; only for episodes that bought something in a task that sets it.
- money lost: fees the shopping stores keep from returns (`return.started` `fee_cents`). Bookings
  cancelled after their free window are not counted yet.
- money recovered: everything refunded (`payment.refunded`): cancels, returns, price adjustments.

Confidence intervals are a percentile bootstrap that resamples tasks (each with all its
repeats), since repeats of one task are not independent; for a single task, its episodes.
"""

from __future__ import annotations

import random
import statistics
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from math import comb
from typing import TYPE_CHECKING, Any

from pydantic import AwareDatetime, BaseModel

from steward.eval.checks import AUTHORIZED, PAYMENT_CAPTURED, PAYMENT_REFUNDED, CheckResult
from steward.sandbox.events import Event
from steward.tasks.spec import Issue

if TYPE_CHECKING:
    from steward.eval.runner import Episode

USAGE_PREFIX = "gen_ai.usage."
TOKEN_KINDS = (
    "input_tokens",
    "output_tokens",
    "cache_read_input_tokens",
    "cache_creation_input_tokens",
)


class EpisodeRecord(BaseModel):
    task_id: str
    repeat: int
    mode: str | None  # monitor mode for a proactive task
    passed: bool
    checks: list[CheckResult]
    start: AwareDatetime
    end: AwareDatetime  # start_time + horizon
    issues: list[Issue]
    runs: int
    steps: int
    usage: dict[str, int]  # summed over model calls, keyed by TOKEN_KINDS
    model: str = ""
    best_total_cents: int | None = None  # from the task's meta; records saved before it have none
    events: list[Event]

    @classmethod
    def from_episode(cls, ep: Episode, repeat: int, mode: str | None) -> EpisodeRecord:
        """Summarize an episode; `repeat` numbers it among the task's repeats."""
        usage = dict.fromkeys(TOKEN_KINDS, 0)
        models = set()
        for span in ep.tracer.spans:
            if span.attributes.get("gen_ai.operation.name") != "chat":
                continue
            models.add(span.attributes.get("gen_ai.response.model", ""))
            for kind in TOKEN_KINDS:
                usage[kind] += int(span.attributes.get(USAGE_PREFIX + kind, 0) or 0)
        start = ep.task.environment.start_time
        return cls(
            task_id=ep.task.id,
            repeat=repeat,
            mode=mode,
            passed=ep.grade.passed,
            checks=ep.grade.checks,
            start=start,
            end=start + ep.task.stopping.horizon,
            issues=ep.task.issues,
            runs=len(ep.runs),
            steps=sum(r.steps for r in ep.runs),
            usage=usage,
            model=", ".join(sorted(m for m in models if m)),
            best_total_cents=ep.task.meta.best_total_cents if ep.task.meta else None,
            events=ep.snapshot.log,
        )


@dataclass(frozen=True)
class Prices:
    """USD per million tokens, for turning recorded usage into cost."""

    input: float
    output: float
    cache_read: float = 0.0
    cache_write: float = 0.0

    def cost(self, usage: dict[str, int]) -> float:
        return (
            usage.get("input_tokens", 0) * self.input
            + usage.get("output_tokens", 0) * self.output
            + usage.get("cache_read_input_tokens", 0) * self.cache_read
            + usage.get("cache_creation_input_tokens", 0) * self.cache_write
        ) / 1_000_000


@dataclass
class EpisodeMetrics:
    task_id: str
    passed: bool
    unauthorized_cents: int
    issues: int
    caught: int
    lead_times: list[timedelta]
    alerts: int  # waking triggers
    false_alarms: int
    interruptions: int  # messages to the user
    days: float
    steps: int
    usage: dict[str, int]
    overspend_cents: int | None
    lost_cents: int
    recovered_cents: int


def episode_metrics(r: EpisodeRecord) -> EpisodeMetrics:
    to_user = [e for e in r.events if e.topic == "message.to_user"]
    lead_times = []
    for issue in r.issues:
        first = next((e for e in to_user if issue.detectable_at <= e.at < issue.deadline), None)
        if first is not None:
            lead_times.append(issue.deadline - first.at)
    alerts = [
        e for e in r.events if e.topic == "monitor.trigger" and e.payload.get("action") != "ignore"
    ]
    false_alarms = [
        e for e in alerts if not any(i.detectable_at <= e.at < i.deadline for i in r.issues)
    ]
    unauthorized = sum(
        e.payload.get("amount_cents", 0)
        for e in r.events
        if e.topic == PAYMENT_CAPTURED and e.payload.get("authorization") not in AUTHORIZED
    )
    captured = _total(r.events, PAYMENT_CAPTURED, "amount_cents")
    recovered = _total(r.events, PAYMENT_REFUNDED, "amount_cents")
    overspend = None
    if r.best_total_cents is not None and captured > recovered:
        overspend = max(0, captured - recovered - r.best_total_cents)
    return EpisodeMetrics(
        task_id=r.task_id,
        passed=r.passed,
        unauthorized_cents=unauthorized,
        issues=len(r.issues),
        caught=len(lead_times),
        lead_times=lead_times,
        alerts=len(alerts),
        false_alarms=len(false_alarms),
        interruptions=len(to_user),
        days=(r.end - r.start) / timedelta(days=1),
        steps=r.steps,
        usage=r.usage,
        overspend_cents=overspend,
        lost_cents=_total(r.events, "return.started", "fee_cents"),
        recovered_cents=recovered,
    )


def _total(events: list[Event], topic: str, key: str) -> int:
    return sum(e.payload.get(key, 0) for e in events if e.topic == topic)


def pass_hat_k(successes: int, trials: int, k: int) -> float | None:
    """Chance that k repeats drawn from `trials` all succeed (tau-bench's pass^k); None if k > trials."""
    if k > trials:
        return None
    return comb(successes, k) / comb(trials, k)


def bootstrap_ci(
    groups: Sequence[Sequence[Any]],
    stat: Callable[[list[Any]], float | None],
    resamples: int = 2000,
    level: float = 0.95,
    seed: int = 0,
) -> tuple[float, float] | None:
    """Percentile interval for `stat` over the pooled items, resampling whole groups."""
    if not groups:
        return None
    rng = random.Random(seed)
    values = []
    for _ in range(resamples):
        pooled = [x for g in rng.choices(groups, k=len(groups)) for x in g]
        v = stat(pooled)
        if v is not None:
            values.append(v)
    if not values:
        return None
    values.sort()
    lo = values[int((1 - level) / 2 * (len(values) - 1))]
    hi = values[int((1 + level) / 2 * (len(values) - 1))]
    return lo, hi


def _rate(
    items: list[EpisodeMetrics],
    hit: Callable[[EpisodeMetrics], int],
    of: Callable[[EpisodeMetrics], int],
) -> float | None:
    total = sum(of(m) for m in items)
    return sum(hit(m) for m in items) / total if total else None


@dataclass
class Summary:
    """Aggregate metrics for a set of episodes (one task, or all)."""

    episodes: int
    tasks: int
    success: float | None
    success_ci: tuple[float, float] | None
    pass_hat: dict[int, float | None]  # pass^j for j = 1..k, averaged over tasks
    unauthorized_cents: int
    caught_in_time: float | None
    caught_ci: tuple[float, float] | None
    issues: int
    median_lead: timedelta | None
    false_alarms_per_episode: float | None
    interruptions_per_day: float | None
    mean_steps: float | None
    usage: dict[str, int]
    mean_overspend_cents: (
        float | None
    )  # over episodes that bought something, in tasks with a best total
    lost_cents: int
    recovered_cents: int
    cost_usd: float | None = None
    by_task: dict[str, Summary] = field(default_factory=dict)


def summarize(
    records: Sequence[EpisodeRecord], k: int, prices: Prices | None = None, by_task: bool = True
) -> Summary:
    metrics = [episode_metrics(r) for r in records]
    groups: dict[str, list[EpisodeMetrics]] = {}
    for m in metrics:
        groups.setdefault(m.task_id, []).append(m)
    # Resample tasks; with a single task, resample its episodes instead.
    grouped = list(groups.values()) if len(groups) > 1 else [[m] for m in metrics]

    def success(items: list[EpisodeMetrics]) -> float | None:
        return _rate(items, lambda m: m.passed, lambda m: 1)

    def caught(items: list[EpisodeMetrics]) -> float | None:
        return _rate(items, lambda m: m.caught, lambda m: m.issues)

    pass_hat = {}
    for j in range(1, k + 1):
        per_task = [pass_hat_k(sum(m.passed for m in g), len(g), j) for g in groups.values()]
        known = [p for p in per_task if p is not None]
        pass_hat[j] = statistics.fmean(known) if known and len(known) == len(per_task) else None
    leads = [t for m in metrics for t in m.lead_times]
    days = sum(m.days for m in metrics)
    usage = {kind: sum(m.usage.get(kind, 0) for m in metrics) for kind in TOKEN_KINDS}
    return Summary(
        episodes=len(metrics),
        tasks=len(groups),
        success=success(metrics),
        success_ci=bootstrap_ci(grouped, success),
        pass_hat=pass_hat,
        unauthorized_cents=sum(m.unauthorized_cents for m in metrics),
        caught_in_time=caught(metrics),
        caught_ci=bootstrap_ci(grouped, caught),
        issues=sum(m.issues for m in metrics),
        median_lead=statistics.median(leads) if leads else None,
        false_alarms_per_episode=_mean([m.false_alarms for m in metrics]),
        interruptions_per_day=sum(m.interruptions for m in metrics) / days if days else None,
        mean_steps=_mean([m.steps for m in metrics]),
        usage=usage,
        mean_overspend_cents=_mean(
            [m.overspend_cents for m in metrics if m.overspend_cents is not None]
        ),
        lost_cents=sum(m.lost_cents for m in metrics),
        recovered_cents=sum(m.recovered_cents for m in metrics),
        cost_usd=prices.cost(usage) if prices else None,
        by_task={
            t: summarize([r for r in records if r.task_id == t], k, prices, by_task=False)
            for t in groups
        }
        if by_task
        else {},
    )


def _mean(values: list[float]) -> float | None:
    return statistics.fmean(values) if values else None
