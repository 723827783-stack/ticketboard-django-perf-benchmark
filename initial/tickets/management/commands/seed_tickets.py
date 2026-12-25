"""Deterministically seed the TicketBoard benchmark dataset.

Usage:
    python manage.py seed_tickets [--tenants 2000] [--tickets 60000]
                                  [--seed 20261225] [--reset]

Default dataset: 2,000 tenants, 60,000 tickets, deterministic given --seed.
Tenant "acme" owns 20% of the tickets (12,000 default) so that both the
cross-tenant board and a single big tenant are realistic hot paths.

Data is 100% synthetic (generated from word lists in this file). No real
production data, credentials or personal information is involved.
"""
from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone

from django.core.management.base import BaseCommand, CommandError
from django.db import connection

from tickets.models import Assignee, Comment, Tenant, Ticket

STATUS_WEIGHTS = [("open", 30), ("in_progress", 25), ("resolved", 30), ("closed", 15)]
PRIORITY_WEIGHTS = [("low", 30), ("medium", 40), ("high", 20), ("urgent", 10)]

SUBJECTS = [
    "Cannot log in after password reset",
    "Invoice PDF is missing the VAT number",
    "Webhook retries are delivered twice",
    "Export to CSV stalls on large date ranges",
    "SSO redirect loop for new members",
    "Search returns deleted records",
    "Billing address cannot be updated",
    "Attachment upload fails over 10 MB",
    "Notification e-mails are delayed",
    "Dashboard widgets show stale numbers",
    "API key rotation returns 500",
    "Timezone of scheduled report is off by one hour",
    "Import wizard skips the last row",
    "Two-factor prompt appears on every request",
    "Plan downgrade keeps the old seat count",
    "Refund status is not shown in the portal",
    "Custom field validation rejects valid input",
    "Audit log misses role changes",
    "Mobile layout overlaps the sidebar",
    "Duplicate ticket created by e-mail intake",
]
DETAILS = [
    "Reproduced on the staging workspace with the default seed data.",
    "Happens for every member of the tenant, not just admins.",
    "Started after the last configuration change; no database migration was run.",
    "The same request succeeds intermittently, roughly one in five attempts.",
    "Error text from the HTTP response is attached below the fold.",
    "Customer reports the problem started two days ago and is blocking their team.",
]
COMMENTERS = ["support-a", "support-b", "ops-bot", "customer", "team-lead", "qa-bot"]
COMMENT_BODIES = [
    "Thanks for the report -- can you confirm the workspace slug?",
    "We reproduced this locally and are investigating.",
    "Found the root cause in the request validation layer.",
    "Fix is on the way; a workaround is to retry the call.",
    "Closing as resolved -- please re-open if it happens again.",
    "Escalating to the platform team.",
    "Attached the request id from our access log.",
    "Confirmed fixed after the rollout.",
]


def _weighted(rng: random.Random, pairs):
    total = sum(w for _, w in pairs)
    pick = rng.uniform(0, total)
    upto = 0.0
    for name, w in pairs:
        upto += w
        if pick <= upto:
            return name
    return pairs[-1][0]


class Command(BaseCommand):
    help = "Seed TicketBoard with a deterministic synthetic dataset."

    def add_arguments(self, parser):
        parser.add_argument("--tenants", type=int, default=2000)
        parser.add_argument("--tickets", type=int, default=60000)
        parser.add_argument("--seed", type=int, default=20261225)
        parser.add_argument("--reset", action="store_true", help="TRUNCATE ticket tables first")

    def handle(self, *args, **opts):
        tenants_n = opts["tenants"]
        tickets_n = opts["tickets"]
        seed = opts["seed"]
        if tenants_n < 1 or tickets_n < 1:
            raise CommandError("--tenants and --tickets must be positive")

        rng = random.Random(seed)
        base = datetime(2026, 12, 1, 0, 0, 0, tzinfo=timezone.utc)

        if opts["reset"]:
            with connection.cursor() as cur:
                cur.execute(
                    'TRUNCATE TABLE tickets_comment, tickets_ticket, tickets_assignee, tickets_tenant RESTART IDENTITY CASCADE'
                )

        # ---- tenants -------------------------------------------------------
        tenant_rows = []
        t0 = base - timedelta(days=400)
        for i in range(tenants_n):
            if i == 0:
                tenant_rows.append((1, "Acme Support", "acme", "enterprise", t0))
            else:
                tenant_rows.append(
                    (i + 1, f"Tenant {i:04d} Support", f"tenant-{i:04d}", "standard", t0)
                )

        # ---- assignees (2 per tenant) --------------------------------------
        assignee_rows = []
        assignee_by_tenant = {}
        aid = 0
        for i in range(tenants_n):
            for k in range(2):
                aid += 1
                name = f"Agent {i:04d}-{k}"
                email = f"agent{i:04d}.{k}@tenant{i:04d}.example.test"
                assignee_rows.append((aid, i + 1, name, email, True))
                assignee_by_tenant.setdefault(i + 1, []).append(aid)

        # ---- tickets -------------------------------------------------------
        n_acme = tickets_n // 5  # acme owns 20%
        n_other = tickets_n - n_acme
        ticket_rows = []
        comment_rows = []
        cid = 0

        comment_weights = [(0, 10), (1, 20), (2, 25), (3, 20), (4, 12), (5, 8), (6, 5)]

        for i in range(tickets_n):
            if i < n_acme:
                tenant_id = 1
            else:
                tenant_id = 2 + ((i - n_acme) % (tenants_n - 1)) if tenants_n > 1 else 1

            status = _weighted(rng, STATUS_WEIGHTS)
            priority = _weighted(rng, PRIORITY_WEIGHTS)

            created = base - timedelta(seconds=rng.randrange(0, 180 * 24 * 3600))
            updated = created + timedelta(seconds=rng.randrange(0, 72 * 3600))
            resolved = None
            if status in ("resolved", "closed"):
                resolved = created + timedelta(seconds=rng.randrange(600, 72 * 3600))

            title = f"[{priority.upper()}] {rng.choice(SUBJECTS)}"
            desc = " ".join(
                [rng.choice(DETAILS) for _ in range(rng.randint(2, 4))]
            )
            desc = f"{desc} (ref #{i:06d})"

            if rng.random() < 0.75:
                assignee_id = rng.choice(assignee_by_tenant[tenant_id])
            else:
                assignee_id = None

            ticket_rows.append(
                (i + 1, tenant_id, title, desc, status, priority, assignee_id, created, updated, resolved)
            )

            n_comments = _weighted(rng, comment_weights)
            for _ in range(n_comments):
                cid += 1
                c_created = created + timedelta(seconds=rng.randrange(0, 5 * 24 * 3600))
                comment_rows.append(
                    (cid, i + 1, rng.choice(COMMENTERS), rng.choice(COMMENT_BODIES), c_created)
                )

        # ---- COPY everything in -------------------------------------------------
        with connection.cursor() as cur:
            with cur.copy(
                "COPY tickets_tenant (id, name, slug, plan, created_at) FROM STDIN"
            ) as cp:
                for row in tenant_rows:
                    cp.write_row(row)
            with cur.copy(
                "COPY tickets_assignee (id, tenant_id, name, email, active) FROM STDIN"
            ) as cp:
                for row in assignee_rows:
                    cp.write_row(row)
            with cur.copy(
                "COPY tickets_ticket (id, tenant_id, title, description, status, priority, "
                "assignee_id, created_at, updated_at, resolved_at) FROM STDIN"
            ) as cp:
                for row in ticket_rows:
                    cp.write_row(row)
            with cur.copy(
                "COPY tickets_comment (id, ticket_id, author, body, created_at) FROM STDIN"
            ) as cp:
                for row in comment_rows:
                    cp.write_row(row)

            cur.execute(
                "SELECT setval(pg_get_serial_sequence('tickets_tenant','id'), (SELECT MAX(id) FROM tickets_tenant))"
            )
            cur.execute(
                "SELECT setval(pg_get_serial_sequence('tickets_assignee','id'), (SELECT MAX(id) FROM tickets_assignee))"
            )
            cur.execute(
                "SELECT setval(pg_get_serial_sequence('tickets_ticket','id'), (SELECT MAX(id) FROM tickets_ticket))"
            )
            cur.execute(
                "SELECT setval(pg_get_serial_sequence('tickets_comment','id'), (SELECT MAX(id) FROM tickets_comment))"
            )

        with connection.cursor() as cur:
            cur.execute("ANALYZE")
        self.stdout.write(
            f"seeded tenants={len(tenant_rows)} assignees={len(assignee_rows)} "
            f"tickets={len(ticket_rows)} comments={len(comment_rows)} "
            f"(seed={seed}, acme={n_acme})"
        )
