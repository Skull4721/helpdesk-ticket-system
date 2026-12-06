"""Service desk KPIs for the manager dashboard.

Computed in Python over a bounded window (default 30 days) so the business-
hours math is identical to the SLA logic and works on SQLite and PostgreSQL.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import timedelta
from statistics import median

from . import clock
from .models import Ticket
from .priority import PRIORITY_LABELS
from .services import resolution_sla, response_sla
from .triage import CATEGORY_LABELS


def _hours(td: timedelta) -> float:
    return round(td.total_seconds() / 3600, 1)


@dataclass
class Dashboard:
    days: int
    created: int = 0
    resolved: int = 0
    open_now: int = 0
    response_met_pct: float | None = None
    resolution_met_pct: float | None = None
    median_first_response_h: float | None = None
    median_resolution_h: float | None = None
    self_service_pct: float | None = None
    reopened: int = 0
    open_by_priority: list[tuple[str, int]] = field(default_factory=list)
    by_category: list[tuple[str, int]] = field(default_factory=list)
    at_risk: list[Ticket] = field(default_factory=list)
    breached: list[Ticket] = field(default_factory=list)
    agent_load: list[tuple[str, int]] = field(default_factory=list)
    triage_override_pct: float | None = None


def _pct(part: int, whole: int) -> float | None:
    return round(100 * part / whole, 1) if whole else None


def build_dashboard(days: int = 30) -> Dashboard:
    now = clock.now()
    since = now - timedelta(days=days)
    d = Dashboard(days=days)

    recent = list(Ticket.objects.filter(created_at__gte=since).select_related("assignee"))
    d.created = len(recent)
    d.by_category = [(CATEGORY_LABELS[c], n) for c, n in Counter(t.category for t in recent).most_common()]
    d.triage_override_pct = _pct(sum(t.category_overridden for t in recent), len(recent))
    d.reopened = Ticket.objects.filter(created_at__gte=since, events__kind="reopened").distinct().count()

    responded = [t for t in recent if t.first_response_at]
    if responded:
        statuses = [response_sla(t) for t in responded]
        d.response_met_pct = _pct(sum(not s.breached for s in statuses), len(statuses))
        d.median_first_response_h = _hours(median(s.used for s in statuses))

    done = [t for t in recent if t.resolved_at]
    d.resolved = len(done)
    if done:
        statuses = [resolution_sla(t) for t in done]
        d.resolution_met_pct = _pct(sum(not s.breached for s in statuses), len(statuses))
        d.median_resolution_h = _hours(median(s.used for s in statuses))
        d.self_service_pct = _pct(sum(t.self_resolved for t in done), len(done))

    open_tickets = list(Ticket.objects.filter(status__in=Ticket.OPEN_STATUSES).select_related("assignee"))
    d.open_now = len(open_tickets)
    counts = Counter(t.priority for t in open_tickets)
    d.open_by_priority = [(PRIORITY_LABELS[p], counts.get(p, 0)) for p in sorted(PRIORITY_LABELS)]
    load = Counter(t.assignee.get_username() if t.assignee else "Unassigned" for t in open_tickets)
    d.agent_load = load.most_common()
    for t in open_tickets:
        s = resolution_sla(t, now)
        t.sla = s
        if s.breached:
            d.breached.append(t)
        elif s.at_risk:
            d.at_risk.append(t)
    d.at_risk.sort(key=lambda t: -t.sla.fraction_used)
    d.breached.sort(key=lambda t: t.priority)
    return d
