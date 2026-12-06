from __future__ import annotations

from datetime import timedelta

from django.conf import settings
from django.db import models
from django.urls import reverse

from .priority import IMPACT_CHOICES, PRIORITY_LABELS, URGENCY_CHOICES
from .triage import CATEGORY_LABELS


class Ticket(models.Model):
    class Status(models.TextChoices):
        NEW = "new", "New"
        IN_PROGRESS = "in_progress", "In progress"
        WAITING_ON_USER = "waiting_on_user", "Waiting on requester"
        RESOLVED = "resolved", "Resolved"
        CLOSED = "closed", "Closed"

    OPEN_STATUSES = (Status.NEW, Status.IN_PROGRESS, Status.WAITING_ON_USER)

    subject = models.CharField(max_length=150)
    description = models.TextField(max_length=5000)
    requester = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="tickets")
    assignee = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="assigned_tickets"
    )
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.NEW)

    category = models.CharField(max_length=20, choices=list(CATEGORY_LABELS.items()), default="general")
    assignment_group = models.CharField(max_length=40, default="Service Desk")
    triage_confidence = models.FloatField(default=0)
    category_overridden = models.BooleanField(default=False)
    security_concern = models.BooleanField(default=False)

    impact = models.PositiveSmallIntegerField(choices=IMPACT_CHOICES)
    urgency = models.PositiveSmallIntegerField(choices=URGENCY_CHOICES)
    priority = models.PositiveSmallIntegerField(choices=list(PRIORITY_LABELS.items()))

    created_at = models.DateTimeField()
    first_response_at = models.DateTimeField(null=True, blank=True)
    resolved_at = models.DateTimeField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    resolution_note = models.TextField(blank=True)
    self_resolved = models.BooleanField(default=False, help_text="Requester fixed it with a help article")

    # SLA clock: time spent waiting on the requester doesn't count.
    sla_paused_total = models.DurationField(default=timedelta(0))
    sla_paused_since = models.DateTimeField(null=True, blank=True)
    # Set once each, so the SLA job notifies exactly once.
    response_breached = models.BooleanField(default=False)
    resolution_at_risk_notified = models.BooleanField(default=False)
    resolution_breached = models.BooleanField(default=False)
    escalated = models.BooleanField(default=False)

    class Meta:
        ordering = ["priority", "created_at"]
        indexes = [
            models.Index(fields=["status", "priority"]),
            models.Index(fields=["requester", "-created_at"]),
            models.Index(fields=["assignee", "status"]),
        ]
        constraints = [
            models.CheckConstraint(condition=models.Q(priority__gte=1, priority__lte=4), name="priority_1_to_4"),
            models.CheckConstraint(
                condition=~models.Q(status="resolved") | models.Q(resolved_at__isnull=False),
                name="resolved_has_timestamp",
            ),
        ]

    def __str__(self) -> str:
        return f"#{self.pk} {self.subject}"

    def get_absolute_url(self) -> str:
        return reverse("tickets:detail", args=[self.pk])

    @property
    def is_open(self) -> bool:
        return self.status in self.OPEN_STATUSES

    @property
    def priority_label(self) -> str:
        return PRIORITY_LABELS[self.priority]


class Comment(models.Model):
    ticket = models.ForeignKey(Ticket, on_delete=models.CASCADE, related_name="comments")
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    body = models.TextField(max_length=5000)
    internal = models.BooleanField(default=False, help_text="Agent-only note, hidden from the requester")
    created_at = models.DateTimeField()

    class Meta:
        ordering = ["created_at", "pk"]

    def __str__(self) -> str:
        return f"Comment on #{self.ticket_id} by {self.author_id}"


class TicketEvent(models.Model):
    """Append-only history: who changed what, and when."""

    ticket = models.ForeignKey(Ticket, on_delete=models.CASCADE, related_name="events")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    kind = models.CharField(max_length=40)
    detail = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField()

    class Meta:
        ordering = ["created_at", "pk"]
        indexes = [models.Index(fields=["kind", "created_at"])]

    def __str__(self) -> str:
        return f"#{self.ticket_id} {self.kind}"
