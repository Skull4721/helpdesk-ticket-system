"""ITIL-style priority: Priority = Impact x Urgency.

Impact = how many people are affected. Urgency = how fast the business is hurt.
This is the matrix most service desks use, so the vocabulary carries over to
real help desk jobs.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

IMPACT_CHOICES = [
    (3, "Just me"),
    (2, "My team or department"),
    (1, "The whole organization"),
]
URGENCY_CHOICES = [
    (3, "Low: I can keep working"),
    (2, "Medium: work is slowed down"),
    (1, "High: I can't work at all"),
]

# (impact, urgency) -> priority. 1 = highest.
MATRIX = {
    (1, 1): 1, (1, 2): 2, (1, 3): 3,
    (2, 1): 2, (2, 2): 3, (2, 3): 4,
    (3, 1): 3, (3, 2): 4, (3, 3): 4,
}

PRIORITY_LABELS = {1: "P1 Critical", 2: "P2 High", 3: "P3 Medium", 4: "P4 Low"}


@dataclass(frozen=True)
class SlaTarget:
    first_response: timedelta
    resolution: timedelta
    around_the_clock: bool  # P1 clocks run 24/7; others only in business hours


SLA_TARGETS: dict[int, SlaTarget] = {
    1: SlaTarget(timedelta(minutes=15), timedelta(hours=4), around_the_clock=True),
    2: SlaTarget(timedelta(hours=1), timedelta(hours=8), around_the_clock=False),
    3: SlaTarget(timedelta(hours=4), timedelta(hours=24), around_the_clock=False),
    4: SlaTarget(timedelta(hours=8), timedelta(hours=40), around_the_clock=False),
}


def calculate_priority(impact: int, urgency: int) -> int:
    try:
        return MATRIX[(impact, urgency)]
    except KeyError:
        raise ValueError(f"impact and urgency must be 1-3, got {impact}, {urgency}") from None
