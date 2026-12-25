"""Data model for TicketBoard.

A multi-tenant support-ticket dashboard: tenants own tickets, tickets can be
assigned to an assignee (belonging to the same tenant) and carry comments.
"""
from django.db import models


class Tenant(models.Model):
    name = models.CharField(max_length=120)
    slug = models.SlugField(max_length=40, unique=True)
    plan = models.CharField(max_length=16, default="standard")
    created_at = models.DateTimeField()

    class Meta:
        db_table = "tickets_tenant"

    def __str__(self) -> str:  # pragma: no cover
        return self.slug


class Assignee(models.Model):
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="assignees")
    name = models.CharField(max_length=120)
    email = models.EmailField(max_length=200)
    active = models.BooleanField(default=True)

    class Meta:
        db_table = "tickets_assignee"


class Ticket(models.Model):
    STATUS_OPEN = "open"
    STATUS_IN_PROGRESS = "in_progress"
    STATUS_RESOLVED = "resolved"
    STATUS_CLOSED = "closed"
    STATUS_CHOICES = [
        (STATUS_OPEN, "Open"),
        (STATUS_IN_PROGRESS, "In progress"),
        (STATUS_RESOLVED, "Resolved"),
        (STATUS_CLOSED, "Closed"),
    ]

    PRIORITY_LOW = "low"
    PRIORITY_MEDIUM = "medium"
    PRIORITY_HIGH = "high"
    PRIORITY_URGENT = "urgent"
    PRIORITY_CHOICES = [
        (PRIORITY_LOW, "Low"),
        (PRIORITY_MEDIUM, "Medium"),
        (PRIORITY_HIGH, "High"),
        (PRIORITY_URGENT, "Urgent"),
    ]

    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="tickets")
    title = models.CharField(max_length=200)
    description = models.TextField()
    status = models.CharField(max_length=16, choices=STATUS_CHOICES)
    priority = models.CharField(max_length=16, choices=PRIORITY_CHOICES)
    assignee = models.ForeignKey(
        Assignee, null=True, blank=True, on_delete=models.SET_NULL, related_name="tickets"
    )
    created_at = models.DateTimeField()
    updated_at = models.DateTimeField()
    resolved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "tickets_ticket"
        # NOTE: the starter schema only has the primary-key and foreign-key
        # indexes Django creates automatically. No composite index exists for
        # the list endpoint's filter + sort pattern.


class Comment(models.Model):
    ticket = models.ForeignKey(Ticket, on_delete=models.CASCADE, related_name="comments")
    author = models.CharField(max_length=80)
    body = models.TextField()
    created_at = models.DateTimeField()

    class Meta:
        db_table = "tickets_comment"
