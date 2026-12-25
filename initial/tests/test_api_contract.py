"""Visible contract tests for TicketBoard (they pass on the starter).

They only check functional behaviour on a small fixture; the independent
acceptance verifier (outside this directory) is the authority for acceptance
and performance.
"""
from __future__ import annotations

import base64
import json
from datetime import datetime, timedelta, timezone

from django.test import TestCase

from tickets.models import Assignee, Comment, Tenant, Ticket


class ApiContractTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        base = datetime(2026, 12, 1, 12, 0, 0, tzinfo=timezone.utc)
        cls.tenant = Tenant.objects.create(id=1, name="Acme", slug="acme", plan="enterprise", created_at=base)
        cls.other = Tenant.objects.create(id=2, name="Other", slug="tenant-0002", plan="standard", created_at=base)
        cls.a1 = Assignee.objects.create(id=1, tenant=cls.tenant, name="Agent A", email="a@example.test")
        cls.a2 = Assignee.objects.create(id=2, tenant=cls.other, name="Agent B", email="b@example.test")
        cls.tickets = []
        for i in range(1, 8):
            t = Ticket.objects.create(
                id=i,
                tenant=cls.tenant if i <= 5 else cls.other,
                title=f"Ticket title {i}",
                description=f"Description for ticket {i}",
                status="open" if i % 2 else "resolved",
                priority="high" if i <= 3 else "low",
                assignee=cls.a1 if i % 2 else None,
                created_at=base + timedelta(minutes=i),
                updated_at=base + timedelta(minutes=i, seconds=30),
                resolved_at=None,
            )
            cls.tickets.append(t)
        Comment.objects.create(ticket=cls.tickets[0], author="ann", body="one", created_at=base)
        Comment.objects.create(ticket=cls.tickets[0], author="bob", body="two", created_at=base + timedelta(minutes=1))

    # ---- list basics ---------------------------------------------------
    def test_list_returns_200_and_expected_keys(self):
        r = self.client.get("/api/tickets/")
        self.assertEqual(r.status_code, 200)
        d = r.json()
        self.assertEqual(set(d), {"items", "count", "limit", "next_cursor"})
        self.assertEqual(d["limit"], 50)

    def test_list_item_fields(self):
        d = self.client.get("/api/tickets/").json()
        item = d["items"][0]
        self.assertEqual(set(item), {"id", "title", "status", "priority", "tenant", "assignee", "comment_count", "created_at", "updated_at"})

    def test_default_ordering_created_at_desc_then_id_desc(self):
        d = self.client.get("/api/tickets/").json()
        ids = [x["id"] for x in d["items"]]
        self.assertEqual(ids, sorted(ids, reverse=True))

    def test_limit_is_respected(self):
        d = self.client.get("/api/tickets/?limit=3").json()
        self.assertEqual(len(d["items"]), 3)
        self.assertEqual(d["limit"], 3)

    def test_count_is_total(self):
        d = self.client.get("/api/tickets/?limit=2").json()
        self.assertEqual(d["count"], 7)

    def test_tenant_filter(self):
        d = self.client.get("/api/tickets/?tenant=acme").json()
        self.assertEqual(d["count"], 5)
        self.assertTrue(all(x["tenant"] == "acme" for x in d["items"]))

    def test_status_filter(self):
        d = self.client.get("/api/tickets/?status=open").json()
        self.assertEqual(d["count"], 4)
        self.assertTrue(all(x["status"] == "open" for x in d["items"]))

    def test_priority_filter(self):
        d = self.client.get("/api/tickets/?priority=high").json()
        self.assertEqual(d["count"], 3)

    def test_assignee_filter(self):
        d = self.client.get("/api/tickets/?assignee_id=1").json()
        self.assertEqual(d["count"], 4)

    def test_q_filter_title_case_insensitive(self):
        d = self.client.get("/api/tickets/?q=TITLE 3").json()
        self.assertEqual(d["count"], 1)

    def test_comment_count(self):
        d = self.client.get("/api/tickets/").json()
        by_id = {x["id"]: x for x in d["items"]}
        self.assertEqual(by_id[1]["comment_count"], 2)
        self.assertEqual(by_id[2]["comment_count"], 0)

    def test_assignee_null(self):
        d = self.client.get("/api/tickets/").json()
        by_id = {x["id"]: x for x in d["items"]}
        self.assertIsNone(by_id[2]["assignee"])
        self.assertEqual(by_id[1]["assignee"]["name"], "Agent A")

    # ---- pagination ------------------------------------------------------
    def test_cursor_walks_all_pages_without_dupes(self):
        seen, cursor, pages = [], None, 0
        while True:
            url = "/api/tickets/?limit=2" + (f"&cursor={cursor}" if cursor else "")
            d = self.client.get(url).json()
            seen += [x["id"] for x in d["items"]]
            pages += 1
            cursor = d["next_cursor"]
            if cursor is None or pages > 10:
                break
        self.assertEqual(len(seen), 7)
        self.assertEqual(len(set(seen)), 7)
        self.assertEqual(seen, sorted(seen, reverse=True))

    def test_last_page_cursor_is_null(self):
        d = self.client.get("/api/tickets/?limit=100").json()
        self.assertIsNone(d["next_cursor"])

    # ---- errors ----------------------------------------------------------
    def test_unknown_tenant_404(self):
        r = self.client.get("/api/tickets/?tenant=nope")
        self.assertEqual(r.status_code, 404)

    def test_invalid_status_400(self):
        self.assertEqual(self.client.get("/api/tickets/?status=bogus").status_code, 400)

    def test_invalid_priority_400(self):
        self.assertEqual(self.client.get("/api/tickets/?priority=nope").status_code, 400)

    def test_invalid_limit_400(self):
        self.assertEqual(self.client.get("/api/tickets/?limit=0").status_code, 400)
        self.assertEqual(self.client.get("/api/tickets/?limit=101").status_code, 400)

    def test_invalid_cursor_400(self):
        self.assertEqual(self.client.get("/api/tickets/?cursor=++bad++").status_code, 400)

    def test_invalid_assignee_id_400(self):
        self.assertEqual(self.client.get("/api/tickets/?assignee_id=abc").status_code, 400)

    # ---- detail ----------------------------------------------------------
    def test_detail_returns_description_and_comments(self):
        r = self.client.get("/api/tickets/1/")
        self.assertEqual(r.status_code, 200)
        d = r.json()
        self.assertEqual(d["description"], "Description for ticket 1")
        self.assertEqual(d["comment_count"], 2)
        self.assertEqual([c["author"] for c in d["comments"]], ["ann", "bob"])

    def test_detail_404(self):
        self.assertEqual(self.client.get("/api/tickets/99999/").status_code, 404)

    # ---- stats -----------------------------------------------------------
    def test_stats_consistency(self):
        d = self.client.get("/api/stats/").json()
        self.assertEqual(d["total"], 7)
        self.assertEqual(sum(d["by_status"].values()), 7)
        self.assertEqual(sum(d["by_priority"].values()), 7)

    def test_stats_tenant_filter(self):
        d = self.client.get("/api/stats/?tenant=acme").json()
        self.assertEqual(d["total"], 5)
