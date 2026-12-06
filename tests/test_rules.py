"""Pure business rules: triage, priority matrix, business-hours SLA math."""

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from tickets.priority import calculate_priority
from tickets.sla import BusinessCalendar, add_business_time, business_time_between, sla_status
from tickets.triage import classify

TZ = ZoneInfo("America/Denver")
CAL = BusinessCalendar(TZ)


def at(y, m, d, h=0, mi=0):
    return datetime(y, m, d, h, mi, tzinfo=TZ)


# ------------------------------------------------------------------ triage
@pytest.mark.parametrize("subject, body, expected", [
    ("Printer offline", "nothing prints", "printer"),
    ("Locked out", "typed my password wrong", "account_access"),
    ("Wi-Fi keeps dropping", "", "network"),
    ("Outlook not receiving email", "", "email"),
    ("Laptop won't turn on", "battery dead?", "hardware"),
    ("Excel crashes", "the application crashes on save", "software"),
    ("Question", "who do I ask about the parking lot?", "general"),
])
def test_classify_categories(subject, body, expected):
    assert classify(subject, body).category == expected


def test_subject_outweighs_body():
    # Body mentions email, but the subject is clearly a printer problem.
    assert classify("Printer jam", "I wanted to print an email").category == "printer"


def test_ambiguous_text_goes_to_human_review():
    r = classify("Printer and wifi and outlook", "")
    assert r.category == "general" and r.needs_review and r.confidence < 0.5


def test_word_boundaries_avoid_false_matches():
    # "reprint" should not match "print"; "scanning" isn't "scan".
    assert classify("Need to reprint a form", "").category == "general"


def test_wide_impact_and_security_signals():
    r = classify("Internet down", "Nobody can get online, the whole office is affected")
    assert r.wide_impact and r.assignment_group == "Network Team"
    assert classify("Weird email", "I think it was phishing").security_concern


# ---------------------------------------------------------------- priority
@pytest.mark.parametrize("impact, urgency, priority", [
    (1, 1, 1), (1, 3, 3), (2, 1, 2), (2, 2, 3), (3, 1, 3), (3, 3, 4),
])
def test_priority_matrix(impact, urgency, priority):
    assert calculate_priority(impact, urgency) == priority


def test_priority_rejects_bad_input():
    with pytest.raises(ValueError):
        calculate_priority(0, 4)


# ----------------------------------------------------------- business hours
def test_same_day_inside_hours():
    assert business_time_between(at(2026, 12, 7, 9), at(2026, 12, 7, 11, 30), CAL) == timedelta(hours=2.5)


def test_overnight_and_weekend_are_skipped():
    # Friday 16:00 -> Monday 10:00 = 1h Friday + 2h Monday.
    assert business_time_between(at(2026, 12, 4, 16), at(2026, 12, 7, 10), CAL) == timedelta(hours=3)


def test_ticket_opened_at_night_starts_next_morning():
    assert add_business_time(at(2026, 12, 7, 22), timedelta(hours=1), CAL) == at(2026, 12, 8, 9)


def test_deadline_rolls_over_weekend():
    assert add_business_time(at(2026, 12, 4, 16), timedelta(hours=2), CAL) == at(2026, 12, 7, 9)


def test_holidays_are_skipped():
    cal = BusinessCalendar(TZ, holidays=frozenset({date(2026, 12, 25)}))
    # Thu 24th 16:00 + 2h: 1h on the 24th, skip Christmas (Fri) and the weekend.
    assert add_business_time(at(2026, 12, 24, 16), timedelta(hours=2), cal) == at(2026, 12, 28, 9)


def test_daylight_saving_week_is_exact():
    # US clocks spring forward Sunday 2027-03-14; business hours stay 8-17 local.
    assert add_business_time(at(2027, 3, 12, 16), timedelta(hours=2), CAL) == at(2027, 3, 15, 9)
    assert business_time_between(at(2027, 3, 12, 8), at(2027, 3, 15, 17), CAL) == timedelta(hours=18)


def test_round_trip_property():
    start = at(2026, 12, 3, 14, 17)
    for hours in (0.5, 3, 9, 17, 40):
        end = add_business_time(start, timedelta(hours=hours), CAL)
        assert business_time_between(start, end, CAL) == timedelta(hours=hours)


def test_bad_inputs():
    with pytest.raises(ValueError):
        business_time_between(datetime(2026, 1, 1), at(2026, 1, 2), CAL)  # naive datetime
    with pytest.raises(ValueError):
        add_business_time(at(2026, 1, 1), timedelta(hours=-1), CAL)
    with pytest.raises(ValueError):
        add_business_time(at(2026, 1, 1), timedelta(hours=1), BusinessCalendar(TZ, workdays=frozenset()))
    with pytest.raises(ValueError):
        BusinessCalendar(TZ, start_hour=17, end_hour=8)


def test_sla_status_states_and_pause():
    common = dict(started=at(2026, 12, 7, 9), target=timedelta(hours=8), cal=CAL,
                  around_the_clock=False, at_risk_fraction=0.75)
    on_track = sla_status(now=at(2026, 12, 7, 11), paused_total=timedelta(0), paused_since=None, **common)
    assert on_track.state == "on_track" and on_track.due_at == at(2026, 12, 7, 17)

    at_risk = sla_status(now=at(2026, 12, 7, 16), paused_total=timedelta(0), paused_since=None, **common)
    assert at_risk.state == "at_risk"

    breached = sla_status(now=at(2026, 12, 8, 9), paused_total=timedelta(0), paused_since=None, **common)
    assert breached.breached and breached.due_at is None

    # Paused since 10:00: only one hour counts, and there's no fixed deadline yet.
    paused = sla_status(now=at(2026, 12, 8, 9), paused_total=timedelta(0), paused_since=at(2026, 12, 7, 10), **common)
    assert paused.used == timedelta(hours=1) and paused.due_at is None and paused.state == "on_track"


def test_around_the_clock_sla_ignores_business_hours():
    s = sla_status(started=at(2026, 12, 5, 22), now=at(2026, 12, 6, 2), target=timedelta(hours=4),
                   paused_total=timedelta(0), paused_since=None, cal=CAL, around_the_clock=True,
                   at_risk_fraction=0.75)
    assert s.used == timedelta(hours=4) and not s.breached and s.at_risk
