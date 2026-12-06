"""The scheduled SLA check (run every few minutes by cron or a task scheduler):

  python manage.py check_slas

* first response overdue  -> flag + tell the assignment group's managers
* resolution 75% used     -> warn the assignee once
* resolution overdue      -> escalate: flag the ticket and notify managers
                             (the assignee keeps ownership)
* resolved N days ago     -> close automatically

Every action is recorded once (flags on the ticket), so running the job twice
never sends duplicate emails.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction

from . import clock
from .models import Ticket
from .roles import MANAGERS
from .services import _event, _notify, close, resolution_sla, response_sla


@dataclass
class RunReport:
    checked: int = 0
    response_breaches: list[int] = field(default_factory=list)
    at_risk_warnings: list[int] = field(default_factory=list)
    escalations: list[int] = field(default_factory=list)
    auto_closed: list[int] = field(default_factory=list)

    def summary(self) -> str:
        return (f"checked {self.checked} open tickets: {len(self.response_breaches)} response breaches, "
                f"{len(self.at_risk_warnings)} at-risk warnings, {len(self.escalations)} escalations, "
                f"{len(self.auto_closed)} auto-closed")


def _manager_emails() -> list[str]:
    User = get_user_model()
    return list(User.objects.filter(groups__name=MANAGERS, is_active=True)
                .exclude(email="").values_list("email", flat=True))


def run_sla_checks(now=None) -> RunReport:
    now = now or clock.now()
    report = RunReport()
    managers = _manager_emails()

    open_ids = list(Ticket.objects.filter(status__in=Ticket.OPEN_STATUSES).values_list("pk", flat=True))
    for pk in open_ids:
        with transaction.atomic():
            # Lock only the ticket row: PostgreSQL can't lock the nullable side of the assignee join.
            t = Ticket.objects.select_for_update(of=("self",)).select_related("assignee").get(pk=pk)
            if not t.is_open:
                continue
            report.checked += 1
            changed = []

            if t.first_response_at is None and not t.response_breached and response_sla(t, now).breached:
                t.response_breached = True
                changed.append("response_breached")
                _event(t, None, "sla_response_breached")
                report.response_breaches.append(t.pk)
                _notify(managers, f"[SLA] Ticket #{t.pk} has no response yet ({t.priority_label})",
                        f"'{t.subject}' passed its first-response target with no reply.")

            res = resolution_sla(t, now)
            if res.at_risk and not t.resolution_at_risk_notified:
                t.resolution_at_risk_notified = True
                changed.append("resolution_at_risk_notified")
                _event(t, None, "sla_at_risk", used_pct=round(res.fraction_used * 100))
                report.at_risk_warnings.append(t.pk)
                _notify([t.assignee.email] if t.assignee else managers,
                        f"[SLA] Ticket #{t.pk} is at risk",
                        f"'{t.subject}' has used {res.fraction_used:.0%} of its resolution time.")

            if res.breached and not t.resolution_breached:
                t.resolution_breached = True
                t.escalated = True
                changed += ["resolution_breached", "escalated"]
                _event(t, None, "escalated", reason="resolution SLA breached")
                report.escalations.append(t.pk)
                _notify(managers, f"[ESCALATION] Ticket #{t.pk} breached its SLA ({t.priority_label})",
                        f"'{t.subject}' is past its resolution target. Assigned to: "
                        f"{t.assignee.get_username() if t.assignee else 'nobody'}.")

            if changed:
                t.save(update_fields=changed)

    cutoff = now - timedelta(days=settings.HELPDESK["AUTO_CLOSE_DAYS"])
    for t in Ticket.objects.filter(status=Ticket.Status.RESOLVED, resolved_at__lte=cutoff):
        close(t)
        report.auto_closed.append(t.pk)
    return report
