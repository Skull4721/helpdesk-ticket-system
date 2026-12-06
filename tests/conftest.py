from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from django.contrib.auth.models import Group

from tickets import clock
from tickets.roles import AGENTS, MANAGERS

DENVER = ZoneInfo("America/Denver")


class Clock:
    """Controllable time for tests: clock.at(...) / clock.advance(hours=2)."""

    def __init__(self, start: datetime):
        self.current = start

    def __call__(self):
        return self.current

    def at(self, dt: datetime) -> None:
        self.current = dt

    def advance(self, **kwargs) -> None:
        from datetime import timedelta

        self.current += timedelta(**kwargs)


@pytest.fixture
def fake_clock(monkeypatch):
    # Monday 2026-12-07 09:00 Denver: inside business hours.
    c = Clock(datetime(2026, 12, 7, 9, 0, tzinfo=DENVER))
    monkeypatch.setattr(clock, "now", c)
    return c


@pytest.fixture
def make_user(django_user_model):
    def make(username, *groups):
        user = django_user_model.objects.create_user(
            username=username, email=f"{username}@example.com", password="correct-horse-battery"
        )
        for name in groups:
            user.groups.add(Group.objects.get_or_create(name=name)[0])
        return user

    return make


@pytest.fixture
def requester(make_user):
    return make_user("alice")


@pytest.fixture
def other_requester(make_user):
    return make_user("bob")


@pytest.fixture
def agent(make_user):
    return make_user("agent1", AGENTS)


@pytest.fixture
def manager(make_user):
    return make_user("boss", MANAGERS)


@pytest.fixture
def ticket(fake_clock, requester):
    from tickets import services

    return services.create_ticket(requester=requester, subject="Printer offline",
                                  description="The front desk printer says offline.", impact=3, urgency=2)
