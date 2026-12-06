"""Business-hours clock math for SLAs.

Pure functions (no database) so the tricky cases are easy to test: tickets
opened at night or on weekends, holidays, deadlines that cross several days,
and time paused while waiting on the requester.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo


@dataclass(frozen=True)
class BusinessCalendar:
    tz: ZoneInfo
    start_hour: int = 8
    end_hour: int = 17
    workdays: frozenset[int] = frozenset({0, 1, 2, 3, 4})
    holidays: frozenset[date] = frozenset()

    def __post_init__(self) -> None:
        if not 0 <= self.start_hour < self.end_hour <= 24:
            raise ValueError("business hours must satisfy 0 <= start < end <= 24")

    @classmethod
    def from_settings(cls, cfg: dict, tz_name: str) -> BusinessCalendar:
        return cls(
            tz=ZoneInfo(tz_name),
            start_hour=cfg["BUSINESS_START_HOUR"],
            end_hour=cfg["BUSINESS_END_HOUR"],
            workdays=frozenset(cfg["BUSINESS_DAYS"]),
            holidays=frozenset(date.fromisoformat(d) for d in cfg["HOLIDAYS"]),
        )

    def is_workday(self, d: date) -> bool:
        return d.weekday() in self.workdays and d not in self.holidays

    def _window(self, d: date) -> tuple[datetime, datetime]:
        """Working hours on day `d`, as UTC instants.

        Built from local wall-clock times, then converted, so 8:00-17:00 stays
        8:00-17:00 on daylight-saving days.
        """
        start = datetime.combine(d, time(self.start_hour), self.tz)
        if self.end_hour == 24:
            end = datetime.combine(d + timedelta(days=1), time(0), self.tz)
        else:
            end = datetime.combine(d, time(self.end_hour), self.tz)
        return start.astimezone(UTC), end.astimezone(UTC)


def _require_aware(*values: datetime) -> None:
    for v in values:
        if v.tzinfo is None:
            raise ValueError("datetimes must be timezone-aware")


def business_time_between(start: datetime, end: datetime, cal: BusinessCalendar) -> timedelta:
    """Working time between two instants (0 if end <= start)."""
    _require_aware(start, end)
    start_u, end_u = start.astimezone(UTC), end.astimezone(UTC)
    if end_u <= start_u:
        return timedelta(0)
    total = timedelta(0)
    day = start_u.astimezone(cal.tz).date()
    last = end_u.astimezone(cal.tz).date()
    while day <= last:
        if cal.is_workday(day):
            w_start, w_end = cal._window(day)
            lo, hi = max(start_u, w_start), min(end_u, w_end)
            if hi > lo:
                total += hi - lo
        day += timedelta(days=1)
    return total


def add_business_time(start: datetime, amount: timedelta, cal: BusinessCalendar) -> datetime:
    """The instant (UTC) that is `amount` of working time after `start`."""
    _require_aware(start)
    if amount < timedelta(0):
        raise ValueError("amount must not be negative")
    current = start.astimezone(UTC)
    remaining = amount
    day = current.astimezone(cal.tz).date()
    for _ in range(3660):  # ~10 years of days: a hard stop if the calendar has no workdays
        if cal.is_workday(day):
            w_start, w_end = cal._window(day)
            current = max(current, w_start)
            if current < w_end:
                available = w_end - current
                if remaining <= available:
                    return current + remaining
                remaining -= available
        day += timedelta(days=1)
    raise ValueError("calendar has no working time")


def elapsed(start: datetime, end: datetime, cal: BusinessCalendar, around_the_clock: bool) -> timedelta:
    _require_aware(start, end)
    if around_the_clock:
        return max(end.astimezone(UTC) - start.astimezone(UTC), timedelta(0))
    return business_time_between(start, end, cal)


def deadline(start: datetime, amount: timedelta, cal: BusinessCalendar, around_the_clock: bool) -> datetime:
    if around_the_clock:
        return start.astimezone(UTC) + amount
    return add_business_time(start, amount, cal)


@dataclass(frozen=True)
class SlaStatus:
    target: timedelta
    used: timedelta
    due_at: datetime | None  # None while paused (deadline not fixed) or once breached
    at_risk_fraction: float

    @property
    def remaining(self) -> timedelta:
        return self.target - self.used

    @property
    def fraction_used(self) -> float:
        return self.used / self.target if self.target else 1.0

    @property
    def breached(self) -> bool:
        return self.used > self.target

    @property
    def at_risk(self) -> bool:
        return not self.breached and self.fraction_used >= self.at_risk_fraction

    @property
    def state(self) -> str:
        return "breached" if self.breached else "at_risk" if self.at_risk else "on_track"


def sla_status(
    *,
    started: datetime,
    now: datetime,
    target: timedelta,
    paused_total: timedelta,
    paused_since: datetime | None,
    cal: BusinessCalendar,
    around_the_clock: bool,
    at_risk_fraction: float,
) -> SlaStatus:
    """How much of an SLA is used, excluding time spent waiting on the requester."""
    used = elapsed(started, now, cal, around_the_clock) - paused_total
    if paused_since is not None:
        used -= elapsed(paused_since, now, cal, around_the_clock)
    used = max(used, timedelta(0))
    if paused_since is not None or used > target:
        due = None  # paused: not fixed yet; breached: already past due
    else:
        due = deadline(now, target - used, cal, around_the_clock)
    return SlaStatus(target=target, used=used, due_at=due, at_risk_fraction=at_risk_fraction)
