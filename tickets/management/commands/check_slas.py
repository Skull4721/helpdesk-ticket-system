from django.core.management.base import BaseCommand

from tickets.escalation import run_sla_checks


class Command(BaseCommand):
    help = "Flag SLA breaches, warn on at-risk tickets, escalate overdue ones, and auto-close resolved tickets."

    def handle(self, *args, **options):
        report = run_sla_checks()
        self.stdout.write(self.style.SUCCESS(report.summary()))
