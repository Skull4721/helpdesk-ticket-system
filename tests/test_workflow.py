"""Ticket lifecycle through the service layer, with a controlled clock."""

from datetime import datetime, timedelta

import pytest
from django.core import mail
from django.core.exceptions import PermissionDenied

from tickets import services
from tickets.escalation import run_sla_checks
from tickets.models import Ticket, TicketEvent
from tickets.services import TransitionError

from .conftest import DENVER

pytestmark = pytest.mark.django_db
S = Ticket.Status


def kinds(ticket):
    return list(ticket.events.values_list("kind", flat=True))


# ---------------------------------------------------------------- creation
def test_create_triages_and_prioritizes(ticket):
    assert ticket.category == "printer"
    assert ticket.assignment_group == "Service Desk"
    assert ticket.priority == 4  # just me + medium urgency
    assert ticket.status == S.NEW
    assert kinds(ticket) == ["created"]


def test_text_saying_everyone_is_affected_raises_impact(fake_clock, requester):
    t = services.create_ticket(requester=requester, subject="Internet down",
                               description="Nobody can get online, the whole office is down", impact=3, urgency=1)
    assert t.impact == 2 and t.priority == 2
    assert "impact_raised" in kinds(t)


def test_security_tickets_are_never_low_priority(fake_clock, requester):
    t = services.create_ticket(requester=requester, subject="Weird email",
                               description="I clicked a phishing link", impact=3, urgency=3)
    assert t.priority == 2 and t.security_concern


def test_confirmation_email_sent(fake_clock, requester, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        services.create_ticket(requester=requester, subject="Printer jam", description="jammed",
                               impact=3, urgency=3)
    assert mail.outbox[0].to == ["alice@example.com"]


# --------------------------------------------------------------- lifecycle
def test_full_lifecycle(fake_clock, ticket, agent, requester):
    fake_clock.advance(minutes=20)
    services.start_work(ticket, actor=agent)
    ticket.refresh_from_db()
    assert ticket.status == S.IN_PROGRESS and ticket.assignee == agent
    assert ticket.first_response_at == fake_clock()

    fake_clock.advance(hours=1)
    services.resolve(ticket, actor=agent, note="Cleared the print queue and restarted the spooler.")
    ticket.refresh_from_db()
    assert ticket.status == S.RESOLVED and ticket.resolved_at

    fake_clock.advance(days=4)
    report = run_sla_checks()
    ticket.refresh_from_db()
    assert ticket.status == S.CLOSED and ticket.pk in report.auto_closed


def test_requesters_cannot_do_agent_work(ticket, requester):
    with pytest.raises(PermissionDenied):
        services.start_work(ticket, actor=requester)
    with pytest.raises(PermissionDenied):
        services.resolve(ticket, actor=requester, note="I fixed it myself somehow")
    with pytest.raises(PermissionDenied):
        services.add_comment(ticket, author=requester, body="secret", internal=True)


def test_other_requesters_cannot_comment(ticket, other_requester):
    with pytest.raises(PermissionDenied):
        services.add_comment(ticket, author=other_requester, body="hi")


def test_invalid_transitions(ticket, agent):
    with pytest.raises(TransitionError, match="at least 10"):
        services.resolve(ticket, actor=agent, note="done")
    services.start_work(ticket, actor=agent)
    with pytest.raises(TransitionError, match="Only new"):
        services.start_work(ticket, actor=agent)
    with pytest.raises(TransitionError, match="Only resolved"):
        services.close(ticket)
    with pytest.raises(TransitionError, match="empty"):
        services.add_comment(ticket, author=agent, body="   ")


def test_assign_only_to_agents(ticket, agent, requester):
    with pytest.raises(TransitionError, match="agents"):
        services.assign(ticket, actor=agent, assignee=requester)
    services.assign(ticket, actor=agent, assignee=agent)
    assert Ticket.objects.get(pk=ticket.pk).assignee == agent


def test_recategorize_records_override(ticket, agent):
    services.recategorize(ticket, actor=agent, category="hardware")
    ticket.refresh_from_db()
    assert ticket.category == "hardware" and ticket.assignment_group == "Desktop Support"
    assert ticket.category_overridden
    ev = TicketEvent.objects.get(ticket=ticket, kind="recategorized")
    assert ev.detail["previous"] == "printer"


# -------------------------------------------------------------- SLA clock
def test_waiting_on_requester_pauses_the_clock(fake_clock, ticket, agent, requester):
    services.start_work(ticket, actor=agent)
    fake_clock.advance(hours=1)
    services.add_comment(ticket, author=agent, body="Which printer exactly?", wait_for_requester=True)
    ticket.refresh_from_db()
    assert ticket.status == S.WAITING_ON_USER
    assert services.resolution_sla(ticket).due_at is None  # paused

    fake_clock.advance(hours=5)  # requester takes 5 business hours to answer
    services.add_comment(ticket, author=requester, body="The one by the front door.")
    ticket.refresh_from_db()
    assert ticket.status == S.IN_PROGRESS
    assert ticket.sla_paused_total == timedelta(hours=5)
    assert services.resolution_sla(ticket).used == timedelta(hours=1)


def test_reopen_continues_the_clock_without_counting_resolved_time(fake_clock, ticket, agent, requester):
    services.start_work(ticket, actor=agent)
    fake_clock.advance(hours=2)
    services.resolve(ticket, actor=agent, note="Restarted the print spooler service.")
    fake_clock.advance(days=1)  # Tuesday 11:00
    services.reopen(ticket, actor=requester, reason="It's offline again.")
    ticket.refresh_from_db()
    assert ticket.status == S.IN_PROGRESS and ticket.resolved_at is None
    assert services.resolution_sla(ticket).used == timedelta(hours=2)


def test_reopen_window_and_rules(fake_clock, ticket, agent, requester, other_requester):
    services.start_work(ticket, actor=agent)
    services.resolve(ticket, actor=agent, note="Replaced the toner cartridge.")
    with pytest.raises(PermissionDenied):
        services.reopen(ticket, actor=other_requester, reason="nope")
    with pytest.raises(TransitionError, match="what's still wrong"):
        services.reopen(ticket, actor=requester, reason=" ")
    fake_clock.advance(days=8)
    with pytest.raises(TransitionError, match="too long ago"):
        services.reopen(ticket, actor=requester, reason="still broken")


def test_closed_tickets_take_no_comments(fake_clock, ticket, agent):
    services.start_work(ticket, actor=agent)
    services.resolve(ticket, actor=agent, note="Replaced the toner cartridge.")
    services.close(ticket)
    with pytest.raises(TransitionError, match="closed"):
        services.add_comment(ticket, author=agent, body="one more thing")


def test_self_service_resolution(fake_clock, ticket, requester, agent):
    services.self_resolve(ticket, actor=requester, article_title="Printer shows offline")
    ticket.refresh_from_db()
    assert ticket.self_resolved and ticket.status == S.RESOLVED
    with pytest.raises(TransitionError):
        services.self_resolve(ticket, actor=requester, article_title="again")


# ------------------------------------------------------------- escalation
def test_escalation_job_is_idempotent(fake_clock, requester, agent, manager):
    # P2 (team impact, high urgency): 1h first response, 8 business hours to resolve.
    t = services.create_ticket(requester=requester, subject="Outlook down for my team",
                               description="email not working", impact=2, urgency=1)
    assert t.priority == 2
    services.assign(t, actor=agent, assignee=agent)

    fake_clock.advance(hours=2)  # no response for 2 hours
    r1 = run_sla_checks()
    assert r1.response_breaches == [t.pk]
    assert any("no response" in m.subject for m in mail.outbox)

    fake_clock.advance(hours=4)  # 6 of 8 hours used = 75%
    r2 = run_sla_checks()
    assert r2.at_risk_warnings == [t.pk] and r2.response_breaches == []
    assert mail.outbox[-1].to == ["agent1@example.com"]

    fake_clock.advance(hours=18)  # Tuesday 9:00: 9 business hours used (the office closed at 17:00)
    r3 = run_sla_checks()
    t.refresh_from_db()
    assert r3.escalations == [t.pk] and t.escalated
    assert mail.outbox[-1].to == ["boss@example.com"]

    sent = len(mail.outbox)
    r4 = run_sla_checks()  # nothing new: no duplicate emails
    assert (r4.response_breaches, r4.at_risk_warnings, r4.escalations) == ([], [], [])
    assert len(mail.outbox) == sent


def test_p1_clock_runs_overnight(fake_clock, requester, manager):
    fake_clock.at(datetime(2026, 12, 11, 22, 0, tzinfo=DENVER))  # Friday 10 PM
    t = services.create_ticket(requester=requester, subject="Internet outage",
                               description="everyone is down", impact=1, urgency=1)
    assert t.priority == 1
    fake_clock.advance(hours=5)  # Saturday 3 AM: past the 4-hour P1 target
    assert run_sla_checks().escalations == [t.pk]


def test_email_failure_does_not_break_updates(fake_clock, ticket, agent, monkeypatch):
    def boom(*a, **k):
        raise ConnectionError("SMTP down")

    monkeypatch.setattr(services, "send_mail", boom)
    services.start_work(ticket, actor=agent)
    services.add_comment(ticket, author=agent, body="On it")  # would email the requester
    assert Ticket.objects.get(pk=ticket.pk).status == S.IN_PROGRESS
