"""Ticket use cases. Views stay thin and call these; each one validates the
change, writes it plus a history event in one transaction, then notifies."""

from __future__ import annotations

import logging
from datetime import timedelta

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.core.mail import send_mail
from django.db import transaction

from . import clock
from .models import Comment, Ticket, TicketEvent
from .priority import SLA_TARGETS, calculate_priority
from .roles import is_agent
from .sla import BusinessCalendar, SlaStatus, elapsed, sla_status
from .triage import ASSIGNMENT_GROUPS, classify

log = logging.getLogger("tickets")
S = Ticket.Status


class TransitionError(Exception):
    """The requested change isn't allowed from the ticket's current state."""


def calendar() -> BusinessCalendar:
    return BusinessCalendar.from_settings(settings.HELPDESK, settings.TIME_ZONE)


def _event(ticket: Ticket, actor, kind: str, **detail) -> None:
    TicketEvent.objects.create(ticket=ticket, actor=actor, kind=kind, detail=detail, created_at=clock.now())


def _notify(to: list[str], subject: str, body: str) -> None:
    to = [t for t in to if t]
    if not to:
        return
    try:
        send_mail(subject, body, None, to)
    except Exception:  # a mail outage must never lose a ticket update
        log.exception("email failed: %s", subject)


# --------------------------------------------------------------- creation
@transaction.atomic
def create_ticket(*, requester, subject: str, description: str, impact: int, urgency: int) -> Ticket:
    triage = classify(subject, description)
    raised_impact = impact
    if triage.wide_impact and impact > 2:
        raised_impact = 2  # "everyone"/"whole office" in the text: at least team-wide
    priority = calculate_priority(raised_impact, urgency)
    if triage.security_concern:
        priority = min(priority, 2)  # possible phishing/malware is never low priority

    now = clock.now()
    ticket = Ticket.objects.create(
        subject=subject.strip(),
        description=description.strip(),
        requester=requester,
        category=triage.category,
        assignment_group=triage.assignment_group,
        triage_confidence=triage.confidence,
        security_concern=triage.security_concern,
        impact=raised_impact,
        urgency=urgency,
        priority=priority,
        created_at=now,
    )
    _event(ticket, requester, "created", priority=priority, category=triage.category,
           confidence=triage.confidence, matched=list(triage.matched))
    if raised_impact != impact:
        _event(ticket, None, "impact_raised", reason="text mentions many people affected",
               requested=impact, applied=raised_impact)
    if triage.security_concern:
        _event(ticket, None, "security_flagged")
    transaction.on_commit(lambda: _notify(
        [requester.email], f"[Ticket #{ticket.pk}] We got your request",
        f"Thanks, we've received '{ticket.subject}' ({ticket.priority_label}). "
        f"Track it at {ticket.get_absolute_url()}"))
    return ticket


# ----------------------------------------------------------- agent actions
def _require_agent(user) -> None:
    if not is_agent(user):
        raise PermissionDenied("Only agents can do that.")


def _record_first_response(ticket: Ticket, now) -> None:
    if ticket.first_response_at is None:
        ticket.first_response_at = now


def _lock(ticket: Ticket) -> Ticket:
    # Row lock so two agents clicking at once can't both apply a transition.
    return Ticket.objects.select_for_update().get(pk=ticket.pk)


@transaction.atomic
def assign(ticket: Ticket, *, actor, assignee) -> Ticket:
    _require_agent(actor)
    if assignee is not None and not is_agent(assignee):
        raise TransitionError("Tickets can only be assigned to agents.")
    ticket = _lock(ticket)
    if not ticket.is_open:
        raise TransitionError("Closed or resolved tickets can't be reassigned.")
    previous = ticket.assignee_id
    ticket.assignee = assignee
    ticket.save(update_fields=["assignee"])
    _event(ticket, actor, "assigned", previous=previous, assignee=assignee.pk if assignee else None)
    return ticket


@transaction.atomic
def recategorize(ticket: Ticket, *, actor, category: str) -> Ticket:
    _require_agent(actor)
    if category not in ASSIGNMENT_GROUPS:
        raise TransitionError("Unknown category.")
    ticket = _lock(ticket)
    if category != ticket.category:
        _event(ticket, actor, "recategorized", previous=ticket.category, category=category,
               triage_confidence=ticket.triage_confidence)
        ticket.category = category
        ticket.assignment_group = ASSIGNMENT_GROUPS[category]
        ticket.category_overridden = True
        ticket.save(update_fields=["category", "assignment_group", "category_overridden"])
    return ticket


@transaction.atomic
def start_work(ticket: Ticket, *, actor) -> Ticket:
    _require_agent(actor)
    ticket = _lock(ticket)
    if ticket.status != S.NEW:
        raise TransitionError("Only new tickets can be started.")
    now = clock.now()
    ticket.status = S.IN_PROGRESS
    _record_first_response(ticket, now)
    if ticket.assignee_id is None:
        ticket.assignee = actor
    ticket.save()
    _event(ticket, actor, "status", to=S.IN_PROGRESS)
    return ticket


def _pause(ticket: Ticket, now) -> None:
    if ticket.sla_paused_since is None:
        ticket.sla_paused_since = now


def _resume(ticket: Ticket, now) -> None:
    if ticket.sla_paused_since is not None:
        target = SLA_TARGETS[ticket.priority]
        ticket.sla_paused_total += elapsed(ticket.sla_paused_since, now, calendar(), target.around_the_clock)
        ticket.sla_paused_since = None


@transaction.atomic
def add_comment(ticket: Ticket, *, author, body: str, internal: bool = False,
                wait_for_requester: bool = False) -> Comment:
    body = body.strip()
    if not body:
        raise TransitionError("Comment can't be empty.")
    agent = is_agent(author)
    if (internal or wait_for_requester) and not agent:
        raise PermissionDenied("Only agents can add internal notes or ask the requester to reply.")
    if not agent and author != ticket.requester:
        raise PermissionDenied
    ticket = _lock(ticket)
    if ticket.status == S.CLOSED:
        raise TransitionError("This ticket is closed. Please open a new one.")

    now = clock.now()
    comment = Comment.objects.create(ticket=ticket, author=author, body=body, internal=internal, created_at=now)
    if agent and not internal:
        _record_first_response(ticket, now)
        if ticket.status == S.NEW:
            ticket.status = S.IN_PROGRESS
        if wait_for_requester and ticket.status == S.IN_PROGRESS:
            ticket.status = S.WAITING_ON_USER
            _pause(ticket, now)
            _event(ticket, author, "status", to=S.WAITING_ON_USER)
        _notify([ticket.requester.email], f"[Ticket #{ticket.pk}] New reply", body)
    elif not agent and ticket.status == S.WAITING_ON_USER:
        # The requester answered: the clock starts again.
        ticket.status = S.IN_PROGRESS
        _resume(ticket, now)
        _event(ticket, author, "status", to=S.IN_PROGRESS, reason="requester replied")
    ticket.save()
    _event(ticket, author, "internal_note" if internal else "comment", comment=comment.pk)
    return comment


@transaction.atomic
def resolve(ticket: Ticket, *, actor, note: str) -> Ticket:
    _require_agent(actor)
    note = note.strip()
    if len(note) < 10:
        raise TransitionError(
            "Describe the fix (at least 10 characters) so the requester and the next agent know what was done."
        )
    ticket = _lock(ticket)
    if not ticket.is_open:
        raise TransitionError("This ticket isn't open.")
    now = clock.now()
    _resume(ticket, now)
    _record_first_response(ticket, now)
    ticket.status = S.RESOLVED
    ticket.resolved_at = now
    ticket.resolution_note = note
    ticket.save()
    _event(ticket, actor, "status", to=S.RESOLVED)
    _notify([ticket.requester.email], f"[Ticket #{ticket.pk}] Resolved",
            f"{note}\n\nNot fixed? Reopen it within {settings.HELPDESK['REOPEN_WINDOW_DAYS']} days.")
    return ticket


@transaction.atomic
def self_resolve(ticket: Ticket, *, actor, article_title: str) -> Ticket:
    """The requester fixed it themselves with a knowledge base article."""
    ticket = _lock(ticket)
    if actor != ticket.requester:
        raise PermissionDenied
    if not ticket.is_open:
        raise TransitionError("This ticket isn't open.")
    now = clock.now()
    _resume(ticket, now)
    ticket.status = S.RESOLVED
    ticket.resolved_at = now
    ticket.self_resolved = True
    ticket.resolution_note = f"Solved by the requester using the help article '{article_title}'."
    ticket.save()
    _event(ticket, actor, "self_resolved", article=article_title)
    return ticket


@transaction.atomic
def reopen(ticket: Ticket, *, actor, reason: str) -> Ticket:
    ticket = _lock(ticket)
    if actor != ticket.requester and not is_agent(actor):
        raise PermissionDenied
    if ticket.status != S.RESOLVED:
        raise TransitionError("Only resolved tickets can be reopened.")
    window = timedelta(days=settings.HELPDESK["REOPEN_WINDOW_DAYS"])
    if clock.now() - ticket.resolved_at > window:
        raise TransitionError("This ticket was resolved too long ago to reopen. Please open a new one.")
    reason = reason.strip()
    if not reason:
        raise TransitionError("Tell us what's still wrong.")
    # The resolution SLA picks up where it left off: time while resolved is excluded.
    ticket.sla_paused_total += elapsed(ticket.resolved_at, clock.now(), calendar(),
                                       SLA_TARGETS[ticket.priority].around_the_clock)
    ticket.status = S.IN_PROGRESS
    ticket.resolved_at = None
    ticket.self_resolved = False
    ticket.save()
    Comment.objects.create(ticket=ticket, author=actor, body=f"Reopened: {reason}", created_at=clock.now())
    _event(ticket, actor, "reopened", reason=reason)
    return ticket


@transaction.atomic
def close(ticket: Ticket, *, actor=None) -> Ticket:
    ticket = _lock(ticket)
    if ticket.status != S.RESOLVED:
        raise TransitionError("Only resolved tickets can be closed.")
    ticket.status = S.CLOSED
    ticket.closed_at = clock.now()
    ticket.save()
    _event(ticket, actor, "status", to=S.CLOSED)
    return ticket


# ------------------------------------------------------------------- SLAs
def response_sla(ticket: Ticket, now=None) -> SlaStatus:
    target = SLA_TARGETS[ticket.priority]
    end = ticket.first_response_at or now or clock.now()
    return sla_status(
        started=ticket.created_at, now=end, target=target.first_response,
        paused_total=timedelta(0), paused_since=None, cal=calendar(),
        around_the_clock=target.around_the_clock, at_risk_fraction=settings.HELPDESK["AT_RISK_FRACTION"],
    )


def resolution_sla(ticket: Ticket, now=None) -> SlaStatus:
    target = SLA_TARGETS[ticket.priority]
    end = ticket.resolved_at or now or clock.now()
    return sla_status(
        started=ticket.created_at, now=end, target=target.resolution,
        paused_total=ticket.sla_paused_total,
        paused_since=None if ticket.resolved_at else ticket.sla_paused_since,
        cal=calendar(), around_the_clock=target.around_the_clock,
        at_risk_fraction=settings.HELPDESK["AT_RISK_FRACTION"],
    )
