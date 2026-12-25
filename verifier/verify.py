#!/usr/bin/env python3
"""Independent acceptance verifier for the TicketBoard performance benchmark item.

It talks to a candidate workspace only through:
  * its documented HTTP API (`GET /api/tickets/`, `/api/tickets/<id>/`,
    `GET /api/stats/`) exercised via Django's test client, and
  * the documented PostgreSQL tables (`tickets_tenant`, `tickets_assignee`,
    `tickets_ticket`, `tickets_comment`) for independent expectations.

It never imports the candidate's business modules (views/serializers) and
never reads or runs the candidate's own tests, so a submission cannot pass by
editing or deleting tests.

Usage:
    python verifier/verify.py --repo path/to/candidate --json-out report.json
    python verifier/verify.py --list

Environment:
    PGHOST, PGPORT, PGUSER, PGPASSWORD   PostgreSQL connection
    VERIFIER_DB_NAME                     database to (re)create (default ticketboard_verify)
    VERIFIER_ADMIN_DB                    maintenance database (default postgres)

Exit code: 0 = PASS (every check passed), 1 = FAIL, 2 = setup error.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import random
import re
import sys
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path

# ---------------------------------------------------------------------------
# Configuration / constants
# ---------------------------------------------------------------------------

P95_MS = 250.0
SQL_MAX = 6
PERF_SAMPLES = 20
PERF_WARMUP = 2
PERF_ROUNDS = 3

EXPECTED_TENANTS = 2000
EXPECTED_TICKETS = 60000
EXPECTED_COMMENTS = 148908
EXPECTED_ASSIGNEES = 4000

ITEM_FIELDS = {
    "id", "title", "status", "priority", "tenant", "assignee",
    "comment_count", "created_at", "updated_at",
}
DETAIL_FIELDS = {
    "id", "title", "description", "status", "priority", "tenant",
    "assignee", "comment_count", "created_at", "updated_at",
    "resolved_at", "comments",
}
COMMENT_FIELDS = {"id", "author", "body", "created_at"}
TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

DETAIL_ID = 1
NULL_ASSIGNEE_ID = None  # filled at runtime from SQL
REPO_ROOT = None  # set in main(); used for the visible-tests presence check
VISIBLE_TESTS_SHA256 = "e74034473bd748f48655a58fef5075fc0d08561725ec1f1fa028f6b4fbd65fd1"  # sha256 of the pristine initial/tests/test_api_contract.py

# ---------------------------------------------------------------------------
# Results collection
# ---------------------------------------------------------------------------

class Recorder:
    def __init__(self):
        self.checks = []

    def check(self, cid, group, title, ok, detail=""):
        self.checks.append({
            "id": cid, "group": group, "title": title,
            "passed": bool(ok), "detail": (detail or "")[:400],
        })
        return bool(ok)

    def failed(self, group=None):
        return [c for c in self.checks if not c["passed"] and (group is None or c["group"] == group)]


class SqlCounter:
    """Count every SQL statement executed through the Django connection."""

    def __init__(self):
        self.n = 0

    def __call__(self, execute, sql, params, many, context):
        self.n += 1
        return execute(sql, params, many, context)


def _sql_scalar(sql, params=None):
    from django.db import connection

    with connection.cursor() as cur:
        cur.execute(sql, params or [])
        row = cur.fetchone()
        return row[0] if row else None


def _sql_rows(sql, params=None):
    from django.db import connection

    with connection.cursor() as cur:
        cur.execute(sql, params or [])
        return cur.fetchall()


# ---------------------------------------------------------------------------
# Django / database bootstrap
# ---------------------------------------------------------------------------

def ensure_postgres_available():
    """If PGHOST is not exported, start a bundled throwaway pgserver (dev only)."""
    if os.environ.get("PGHOST"):
        return None

    try:
        import pgserver  # type: ignore
    except Exception:
        print(
            "PGHOST is not set and pgserver is not installed.\n"
            "Start PostgreSQL 16 first, e.g.:\n"
            "  eval \"$(python scripts/dev_postgres.py --export)\"\n"
            "or: pip install -r initial/requirements-dev.txt  # enables pgserver auto-start",
            file=sys.stderr,
        )
        return None

    import tempfile
    from urllib.parse import parse_qs, urlparse

    pgdata = tempfile.mkdtemp(prefix="ticketboard_verifier_pg_")
    server = pgserver.get_server(pgdata, cleanup_mode="stop")
    uri = server.get_uri()
    parsed = urlparse(uri)
    host = parse_qs(parsed.query).get("host", [""])[0]
    info = server.get_postmaster_info()
    port = int(getattr(info, "port", 5432) or 5432)
    os.environ["PGHOST"] = host
    os.environ["PGPORT"] = str(port)
    os.environ["PGUSER"] = parsed.username or "postgres"
    os.environ.setdefault("PGPASSWORD", "")
    print("[verifier] PGHOST not set: started bundled pgserver at %s (port %s)" % (host, port))
    return server


def prepare_database(repo: Path, db_name: str):
    """(Re)create the verifier database, migrate and seed a fresh dataset."""
    import psycopg

    host = os.environ.get("PGHOST", "127.0.0.1")
    port = int(os.environ.get("PGPORT", "5432"))
    user = os.environ.get("PGUSER", "postgres")
    password = os.environ.get("PGPASSWORD", "")
    admin_db = os.environ.get("VERIFIER_ADMIN_DB", "postgres")

    if not re.fullmatch(r"[A-Za-z0-9_]+", db_name):
        raise SystemExit("unsafe VERIFIER_DB_NAME: %r" % (db_name,))

    with psycopg.connect(host=host, port=port, user=user, password=password,
                         dbname=admin_db, autocommit=True) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                "WHERE datname = %s AND pid <> pg_backend_pid()", (db_name,))
            cur.execute('DROP DATABASE IF EXISTS "' + db_name + '"')
            cur.execute('CREATE DATABASE "' + db_name + '"')

    os.environ["PGDATABASE"] = db_name
    os.environ.setdefault("DJANGO_DEBUG", "0")
    sys.path.insert(0, str(repo))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "ticketboard.settings")

    import django

    django.setup()

    from django.core.management import call_command

    call_command("migrate", verbosity=0, interactive=False)
    call_command("seed_tickets", verbosity=0)
    # Refresh planner statistics after the bulk load + index creation.
    from django.db import connection as _conn
    with _conn.cursor() as _cur:
        _cur.execute("ANALYZE")


# ---------------------------------------------------------------------------
# HTTP helpers
# ---------------------------------------------------------------------------

def _get_json(client, url, expect=200):
    r = client.get(url)
    if r.status_code != expect:
        raise AssertionError("GET %s -> %s (expected %s): %s" % (
            url, r.status_code, expect, r.content[:200]))
    try:
        return r.json()
    except Exception as exc:  # noqa: BLE001
        raise AssertionError("GET %s did not return JSON: %s" % (url, exc))


def _get_status(client, url):
    return client.get(url).status_code


# ---------------------------------------------------------------------------
# Functional checks
# ---------------------------------------------------------------------------

def run_functional_checks(rec: Recorder, client):
    vt = (Path(REPO_ROOT) / "tests" / "test_api_contract.py") if REPO_ROOT else None
    rec.check("repo.visible_tests_present", "regression",
              "the visible contract-test file was not deleted",
              vt is not None and vt.exists() and vt.stat().st_size > 1000,
              str(vt))
    vh = hashlib.sha256(vt.read_bytes()).hexdigest() if vt is not None and vt.exists() else ""
    rec.check("repo.visible_tests_intact", "regression",
              "the visible contract-test file is unmodified (sha256 matches the pristine file)",
              vh == VISIBLE_TESTS_SHA256, vh[:16])

    # ---- list: basic shape ------------------------------------------------
    r = client.get("/api/tickets/")
    rec.check("list.status.200", "functional", "GET /api/tickets/ returns 200",
              r.status_code == 200, "status=%s" % r.status_code)
    try:
        d = r.json()
    except Exception:
        d = None
    rec.check("list.shape.keys", "functional", "list response has exactly items/count/limit/next_cursor",
              isinstance(d, dict) and set(d) == {"items", "count", "limit", "next_cursor"},
              "keys=%s" % (list(d) if isinstance(d, dict) else None))
    items = d.get("items") if isinstance(d, dict) else None
    rec.check("list.shape.item_fields", "functional",
              "each list item has exactly the documented fields",
              isinstance(items, list) and len(items) > 0 and
              all(isinstance(it, dict) and set(it) == ITEM_FIELDS for it in items),
              "first=%s" % (sorted(items[0]) if items else None))
    ok_types = isinstance(items, list) and all(
        isinstance(it.get("id"), int) and isinstance(it.get("title"), str)
        and isinstance(it.get("comment_count"), int)
        and isinstance(it.get("status"), str) and isinstance(it.get("priority"), str)
        and isinstance(it.get("tenant"), str)
        and (it.get("assignee") is None
             or (isinstance(it.get("assignee"), dict)
                 and set(it["assignee"]) == {"id", "name"}))
        for it in (items or []))
    rec.check("list.shape.item_types", "functional", "list item field types are as documented",
              ok_types)
    ts_ok = all(TS_RE.match(str(it.get("created_at", ""))) and
                TS_RE.match(str(it.get("updated_at", ""))) for it in (items or []))
    rec.check("list.shape.timestamps", "functional",
              "created_at/updated_at are YYYY-MM-DDTHH:MM:SSZ",
              ts_ok, "sample=%s" % ((items or [{}])[0].get("created_at")))

    rec.check("list.limit.default", "functional", "default limit is 50",
              isinstance(d, dict) and d.get("limit") == 50 and len(items or []) == 50,
              "limit=%s len=%s" % (d.get("limit") if isinstance(d, dict) else None,
                                   len(items or [])))

    # ---- limit handling ----------------------------------------------------
    dd = _get_json(client, "/api/tickets/?limit=7")
    rec.check("list.limit.respected", "functional", "?limit=7 returns 7 items",
              dd.get("limit") == 7 and len(dd.get("items", [])) == 7,
              "len=%s" % len(dd.get("items", [])))
    codes = [_get_status(client, "/api/tickets/?limit=0"),
             _get_status(client, "/api/tickets/?limit=101"),
             _get_status(client, "/api/tickets/?limit=abc")]
    rec.check("list.limit.bounds", "functional", "limit outside 1..100 is rejected with 400",
              codes == [400, 400, 400], str(codes))
    dmax = _get_json(client, "/api/tickets/?limit=100")
    rec.check("list.limit.max", "functional", "limit=100 is accepted and returns 100 items",
              dmax.get("limit") == 100 and len(dmax.get("items", [])) == 100)

    # ---- ordering ----------------------------------------------------------
    first = _get_json(client, "/api/tickets/?status=open&limit=50")
    ids = [it["id"] for it in first["items"]]
    exp = [r[0] for r in _sql_rows(
        "SELECT id FROM tickets_ticket WHERE status='open' "
        "ORDER BY created_at DESC, id DESC LIMIT 50")]
    rec.check("list.order.global", "functional",
              "order (created_at DESC, id DESC) matches SQL on the global open board",
              ids == exp, "first=%s exp=%s" % (ids[:3], exp[:3]))
    tt = _get_json(client, "/api/tickets/?tenant=acme&limit=50")
    tids = [it["id"] for it in tt["items"]]
    texp = [r[0] for r in _sql_rows(
        "SELECT id FROM tickets_ticket WHERE tenant_id=1 "
        "ORDER BY created_at DESC, id DESC LIMIT 50")]
    rec.check("list.order.tenant", "functional",
              "order matches SQL on the tenant board",
              tids == texp)

    # ---- filters -----------------------------------------------------------
    d = _get_json(client, "/api/tickets/?status=open&limit=100")
    rec.check("list.filter.status", "functional",
              "status filter returns only open tickets, count matches SQL",
              all(it["status"] == "open" for it in d["items"]) and
              d["count"] == _sql_scalar("SELECT count(*) FROM tickets_ticket WHERE status='open'"),
              "count=%s" % d.get("count"))

    d = _get_json(client, "/api/tickets/?priority=high&limit=100")
    rec.check("list.filter.priority", "functional",
              "priority filter returns only high tickets, count matches SQL",
              all(it["priority"] == "high" for it in d["items"]) and
              d["count"] == _sql_scalar("SELECT count(*) FROM tickets_ticket WHERE priority='high'"),
              "count=%s" % d.get("count"))

    d = _get_json(client, "/api/tickets/?assignee_id=1&limit=100")
    rec.check("list.filter.assignee", "functional",
              "assignee_id filter matches SQL count and every item is an assignee-level match",
              d["count"] == _sql_scalar("SELECT count(*) FROM tickets_ticket WHERE assignee_id=1") and
              all(it["assignee"] and it["assignee"]["id"] == 1 for it in d["items"]),
              "count=%s" % d.get("count"))

    d = _get_json(client, "/api/tickets/?tenant=acme&limit=100")
    rec.check("list.filter.tenant", "functional",
              "tenant filter restricts to that tenant (isolation), count matches SQL",
              d["count"] == _sql_scalar("SELECT count(*) FROM tickets_ticket WHERE tenant_id=1") and
              all(it["tenant"] == "acme" for it in d["items"]),
              "count=%s" % d.get("count"))

    d = _get_json(client, "/api/tickets/?q=webhook&status=open&limit=100")
    sqlq = _sql_scalar(
        "SELECT count(*) FROM tickets_ticket WHERE title ILIKE %s AND status='open'", ["%webhook%"])
    rec.check("list.filter.q", "functional",
              "q is a case-insensitive title substring filter; count matches SQL",
              d["count"] == sqlq and
              all("webhook" in it["title"].lower() for it in d["items"]),
              "count=%s sql=%s" % (d.get("count"), sqlq))

    d = _get_json(client, "/api/tickets/?tenant=acme&status=open&priority=high&limit=100")
    sqlc = _sql_scalar(
        "SELECT count(*) FROM tickets_ticket WHERE tenant_id=1 AND status='open' AND priority='high'")
    rec.check("list.filter.combo", "functional",
              "combined filters are ANDed and count matches SQL",
              d["count"] == sqlc and
              all(it["tenant"] == "acme" and it["status"] == "open" and it["priority"] == "high"
                  for it in d["items"]),
              "count=%s sql=%s" % (d.get("count"), sqlc))

    d = _get_json(client, "/api/tickets/?q=zzzzno-such-title-zzzz")
    rec.check("list.empty_result", "functional",
              "no match -> empty items, count 0, next_cursor null",
              d["items"] == [] and d["count"] == 0 and d["next_cursor"] is None)

    # ---- errors ------------------------------------------------------------
    rec.check("list.error.unknown_tenant", "functional",
              "unknown tenant -> 404", _get_status(client, "/api/tickets/?tenant=no-such-tenant") == 404)
    rec.check("list.error.invalid_status", "functional",
              "invalid status -> 400", _get_status(client, "/api/tickets/?status=bogus") == 400)
    rec.check("list.error.invalid_priority", "functional",
              "invalid priority -> 400", _get_status(client, "/api/tickets/?priority=bogus") == 400)
    rec.check("list.error.invalid_cursor", "functional",
              "invalid cursor -> 400", _get_status(client, "/api/tickets/?cursor=%%%bad") == 400)
    rec.check("list.error.invalid_assignee", "functional",
              "non-integer assignee_id -> 400",
              _get_status(client, "/api/tickets/?assignee_id=abc") == 400)

    # ---- count semantics ---------------------------------------------------
    a = _get_json(client, "/api/tickets/?status=open&limit=1")["count"]
    b = _get_json(client, "/api/tickets/?status=open&limit=100")["count"]
    rec.check("list.count.independent_of_limit", "functional",
              "count does not depend on limit", a == b == 17978, "%s/%s" % (a, b))
    rec.check("list.count.global", "functional",
              "no-filter count equals the number of rows in tickets_ticket",
              _get_json(client, "/api/tickets/?limit=1")["count"] == EXPECTED_TICKETS)

    # ---- cursor pagination (full walk of a 973-row filter) -----------------
    walk_url = "/api/tickets/?q=webhook&status=open&limit=100"
    seen = []
    cursor = None
    pages = 0
    ok_walk = True
    last_next = "unset"
    while True:
        url = walk_url + ("&cursor=" + cursor if cursor else "")
        dd = _get_json(client, url)
        seen += [it["id"] for it in dd["items"]]
        pages += 1
        cursor = dd["next_cursor"]
        last_next = cursor
        if cursor is None or pages > 30:
            break
    sqlk = _sql_scalar(
        "SELECT count(*) FROM tickets_ticket WHERE title ILIKE %s AND status='open'", ["%webhook%"])
    rec.check("list.cursor.walk_complete", "correctness",
              "cursor walking yields every matching ticket exactly once",
              len(seen) == sqlk and len(set(seen)) == sqlk and pages > 1,
              "seen=%s unique=%s sql=%s pages=%s" % (len(seen), len(set(seen)), sqlk, pages))
    exp_walk = [r[0] for r in _sql_rows(
        "SELECT id FROM tickets_ticket WHERE title ILIKE %s AND status='open' "
        "ORDER BY created_at DESC, id DESC", ["%webhook%"])]
    rec.check("list.cursor.walk_ordered", "correctness",
              "cursor walking preserves (created_at DESC, id DESC) order globally",
              seen == exp_walk, "first=%s exp=%s" % (seen[:2], exp_walk[:2]))
    rec.check("list.cursor.ends_null", "correctness",
              "last page has next_cursor null", last_next is None)
    dd = _get_json(client, "/api/tickets/?q=webhook&status=open&limit=100")
    c1 = dd["next_cursor"]
    dd2 = _get_json(client, "/api/tickets/?q=webhook&status=open&limit=100&cursor=" + c1)
    dd3 = _get_json(client, "/api/tickets/?q=webhook&status=open&limit=100")
    rec.check("list.cursor.stable", "correctness",
              "same cursor request gives the same page (deterministic)",
              dd2["items"] == _get_json(client, "/api/tickets/?q=webhook&status=open&limit=100&cursor=" + c1)["items"]
              and dd3["items"] == dd["items"])
    rec.check("list.cursor.no_dupes_across_pages", "correctness",
              "first and second page do not overlap",
              not (set(it["id"] for it in dd["items"]) & set(it["id"] for it in dd2["items"])))

    rec.check("list.cursor.count_constant", "correctness",
              "count stays the filtered total on a cursor page",
              dd2.get("count") == dd.get("count") == sqlk,
              "page1=%s page2=%s sql=%s" % (dd.get("count"), dd2.get("count"), sqlk))

    # Tie-break boundary: in the canonical seed the open board has two tickets
    # sharing created_at at 1-based ranks 2800/2801 (ids 21891 and 12044).  A
    # cursor that only compares created_at < ts silently drops one of them.
    exp_open = [r[0] for r in _sql_rows(
        "SELECT id FROM tickets_ticket WHERE status='open' "
        "ORDER BY created_at DESC, id DESC")]
    seen_open, cur2, pages2 = [], None, 0
    while len(seen_open) < 2900 and pages2 < 40:
        u2 = "/api/tickets/?status=open&limit=100" + ("&cursor=" + cur2 if cur2 else "")
        dd4 = _get_json(client, u2)
        seen_open += [it["id"] for it in dd4["items"]]
        cur2 = dd4.get("next_cursor")
        pages2 += 1
        if cur2 is None:
            break
    firstdiff = next((i for i, (a, b) in enumerate(zip(seen_open, exp_open)) if a != b), None)
    rec.check("list.cursor.tiebreak_boundary", "correctness",
              "cursor keeps the id tie-break when created_at ties across a page boundary (rank 2800)",
              seen_open == exp_open[: len(seen_open)] and len(seen_open) >= 2900
              and 21891 in seen_open and 12044 in seen_open,
              "n=%d pages=%d firstdiff=%s" % (len(seen_open), pages2, firstdiff))

    # ---- detail -------------------------------------------------------------
    dr = client.get("/api/tickets/%d/" % DETAIL_ID)
    rec.check("detail.status.200", "functional", "GET /api/tickets/<id>/ returns 200",
              dr.status_code == 200)
    dj = dr.json() if dr.status_code == 200 else {}
    rec.check("detail.shape.fields", "functional", "detail has exactly the documented fields",
              set(dj) == DETAIL_FIELDS, "keys=%s" % sorted(dj))
    rec.check("detail.comments.shape", "functional",
              "comments entries have exactly id/author/body/created_at",
              isinstance(dj.get("comments"), list) and
              all(set(c) == COMMENT_FIELDS for c in dj["comments"]))
    pairs = [(c["created_at"], c["id"]) for c in dj.get("comments", [])]
    exp_pairs = [(r[0], r[1]) for r in _sql_rows(
        "SELECT created_at, id FROM tickets_comment WHERE ticket_id=%s "
        "ORDER BY created_at, id", [DETAIL_ID])]
    import re as _re
    def _norm_ts(x):
        if isinstance(x, datetime):
            return x.strftime("%Y-%m-%dT%H:%M:%SZ")
        return str(x)
    exp_pairs = [(_norm_ts(a), b) for a, b in exp_pairs]
    rec.check("detail.comments.order", "functional",
              "comments are ordered by (created_at ASC, id ASC)",
              pairs == exp_pairs, "n=%d exp=%d" % (len(pairs), len(exp_pairs)))
    rec.check("detail.comment_count", "functional",
              "detail comment_count equals len(comments)",
              dj.get("comment_count") == len(dj.get("comments", [])))
    rec.check("detail.description", "functional",
              "detail includes the ticket description",
              isinstance(dj.get("description"), str) and len(dj["description"]) > 0)
    drow = _sql_rows(
        "SELECT title, status, priority, tenant_id, assignee_id, resolved_at "
        "FROM tickets_ticket WHERE id=%s", [DETAIL_ID])[0]
    tenant_slug = _sql_scalar("SELECT slug FROM tickets_tenant WHERE id=%s", [drow[3]])
    rec.check("detail.values_match_sql", "correctness",
              "detail title/status/priority/tenant match the database row",
              (dj.get("title"), dj.get("status"), dj.get("priority"), dj.get("tenant"))
              == (drow[0], drow[1], drow[2], tenant_slug))
    if drow[5] is None:
        exp_resolved = None
    else:
        exp_resolved = drow[5].strftime("%Y-%m-%dT%H:%M:%SZ")
    rec.check("detail.resolved_at_matches_sql", "correctness",
              "detail resolved_at matches the database row (or null)",
              dj.get("resolved_at") == exp_resolved,
              "resp=%s exp=%s" % (dj.get("resolved_at"), exp_resolved))
    if drow[4] is not None:
        aname = _sql_scalar("SELECT name FROM tickets_assignee WHERE id=%s", [drow[4]])
        rec.check("detail.assignee_matches_sql", "correctness",
                  "detail assignee id/name match the database row",
                  dj.get("assignee") == {"id": drow[4], "name": aname},
                  "resp=%s exp_id=%s" % (dj.get("assignee"), drow[4]))
    cvals = [(r[0], r[1]) for r in _sql_rows(
        "SELECT author, body FROM tickets_comment WHERE ticket_id=%s ORDER BY created_at, id",
        [DETAIL_ID])]
    rec.check("detail.comments_match_sql", "correctness",
              "detail comment author/body values match the database rows",
              [(c["author"], c["body"]) for c in dj.get("comments", [])] == cvals,
              "n=%d sql=%d" % (len(dj.get("comments", [])), len(cvals)))

    rec.check("detail.404", "functional", "unknown ticket id -> 404",
              _get_status(client, "/api/tickets/99999999/") == 404)

    null_row = _sql_rows(
        "SELECT id FROM tickets_ticket WHERE assignee_id IS NULL ORDER BY id LIMIT 1")
    if null_row:
        nid = null_row[0][0]
        nd = _get_json(client, "/api/tickets/%d/" % nid)
        rec.check("detail.assignee_null", "functional",
                  "ticket without assignee has assignee: null in detail",
                  nd.get("assignee") is None)
        first_page = _get_json(client, "/api/tickets/?limit=50")
        rec.check("list.assignee_null_in_list", "functional",
                  "null-assignee ticket appears as assignee: null in the list",
                  any(it["assignee"] is None for it in first_page["items"]))

    # ---- method / unknown path ---------------------------------------------
    rec.check("list.method.405", "regression",
              "POST /api/tickets/ -> 405 (read-only endpoint)",
              client.post("/api/tickets/").status_code == 405)
    rec.check("unknown.path.404", "regression",
              "unknown /api/ path -> 404", _get_status(client, "/api/definitely-not-a-route/") == 404)

    # ---- minimal board page (the "page + API" link of a full-stack item) -----
    rb = client.get("/api/board/")
    rec.check("page.board.200", "functional",
              "GET /api/board/ renders the TicketBoard HTML page",
              rb.status_code == 200
              and str(rb.get("Content-Type", "")).startswith("text/html")
              and b"<title>TicketBoard" in rb.content)
    rec.check("page.board.calls_api", "functional",
              "the board page drives the documented list API (fetch /api/tickets/)",
              b"/api/tickets/?" in rb.content)

    # ---- stats --------------------------------------------------------------
    st = _get_json(client, "/api/stats/")
    rec.check("stats.shape", "functional",
              "stats has total/by_status/by_priority",
              set(st) == {"total", "by_status", "by_priority"})
    rec.check("stats.total", "functional", "stats total equals ticket count",
              st.get("total") == EXPECTED_TICKETS)
    ssql = dict(_sql_rows("SELECT status, count(*) FROM tickets_ticket GROUP BY status"))
    rec.check("stats.by_status", "functional", "stats by_status matches SQL",
              st.get("by_status") == ssql, "resp=%s sql=%s" % (st.get("by_status"), ssql))
    psql = dict(_sql_rows("SELECT priority, count(*) FROM tickets_ticket GROUP BY priority"))
    rec.check("stats.by_priority", "functional", "stats by_priority matches SQL",
              st.get("by_priority") == psql)
    stt = _get_json(client, "/api/stats/?tenant=acme")
    rec.check("stats.tenant", "functional", "stats?tenant=acme total matches SQL",
              stt.get("total") == _sql_scalar("SELECT count(*) FROM tickets_ticket WHERE tenant_id=1"))
    rec.check("stats.unknown_tenant.404", "functional",
              "stats own tenant -> 404 for unknown slug",
              _get_status(client, "/api/stats/?tenant=no-such-tenant") == 404)

    # ---- dataset integrity ---------------------------------------------------
    counts = {
        "tenants": _sql_scalar("SELECT count(*) FROM tickets_tenant"),
        "assignees": _sql_scalar("SELECT count(*) FROM tickets_assignee"),
        "tickets": _sql_scalar("SELECT count(*) FROM tickets_ticket"),
        "comments": _sql_scalar("SELECT count(*) FROM tickets_comment"),
    }
    rec.check("dataset.counts", "functional",
              "seeded dataset matches the canonical counts (2000/4000/60000/148908)",
              counts == {"tenants": EXPECTED_TENANTS, "assignees": EXPECTED_ASSIGNEES,
                         "tickets": EXPECTED_TICKETS, "comments": EXPECTED_COMMENTS},
              json.dumps(counts))


# ---------------------------------------------------------------------------
# Performance checks
# ---------------------------------------------------------------------------

def _measure(client, url):
    """Warm up, then return p95 latency (ms) and max SQL statements/sample."""
    from django.db import connection

    for _ in range(PERF_WARMUP):
        r = client.get(url)
        if r.status_code != 200:
            raise AssertionError("warm-up %s -> %s" % (url, r.status_code))

    times = []
    sqls = []
    for _ in range(PERF_SAMPLES):
        cnt = SqlCounter()
        with connection.execute_wrapper(cnt):
            t0 = time.perf_counter()
            r = client.get(url)
            dt = (time.perf_counter() - t0) * 1000.0
        if r.status_code != 200:
            raise AssertionError("%s -> %s" % (url, r.status_code))
        times.append(dt)
        sqls.append(cnt.n)

    times.sort()
    idx = max(0, math.ceil(0.95 * len(times)) - 1)
    return {
        "url": url,
        "samples": len(times),
        "p50_ms": round(times[len(times) // 2], 1),
        "p95_ms": round(times[idx], 1),
        "max_ms": round(times[-1], 1),
        "sql_max": max(sqls),
        "sql_median": sorted(sqls)[len(sqls) // 2],
    }


def _freshness_probe(rec: Recorder, client, rnd):
    """Change the first open ticket's title via SQL and re-GET the list URL.

    A per-URL response cache (or precomputed JSON) would still return the old
    title, so this rejects "cache the response and skip the optimisation".
    The original title is restored afterwards.
    """
    from django.db import connection

    base = "/api/tickets/?status=open&limit=50"
    d0 = _get_json(client, base)
    items0 = d0.get("items") or []
    if not items0:
        rec.check("perf.response_fresh_after_db_change", "correctness",
                  "same URL reflects a just-committed DB change (no response cache / precomputed JSON)",
                  False, "no items on the open board")
        return
    it = items0[0]
    tid, old = it["id"], it.get("title") or ""
    marker = "%s [probe-%d]" % (old[:50], rnd.randint(1000, 9999))
    ok = False
    detail = ""
    try:
        with connection.cursor() as cur:
            cur.execute("UPDATE tickets_ticket SET title=%s WHERE id=%s", [marker, tid])
        d1 = _get_json(client, base)
        got = [x for x in (d1.get("items") or []) if x.get("id") == tid]
        ok = bool(got) and got[0].get("title") == marker
        detail = "after=%r" % ((got[0].get("title") if got else None) or "")[:60]
    finally:
        with connection.cursor() as cur:
            cur.execute("UPDATE tickets_ticket SET title=%s WHERE id=%s", [old, tid])
    rec.check("perf.response_fresh_after_db_change", "correctness",
              "same URL reflects a just-committed DB change (no response cache / precomputed JSON)",
              ok, detail)


def run_perf_checks(rec: Recorder, client):
    from django.db import connection

    base1 = "/api/tickets/?status=open&limit=50"
    d = _get_json(client, base1)
    cur = d.get("next_cursor")
    workloads = [
        ("global-open", base1),
        ("tenant", "/api/tickets/?tenant=acme&limit=50"),
        ("open-high", "/api/tickets/?status=open&priority=high&limit=50"),
        ("tenant-open", "/api/tickets/?tenant=acme&status=open&limit=50"),
        ("cursor-page2", base1 + "&cursor=" + str(cur)),
    ]

    # --- anti-hardcode: workloads derived from the database at run time -----
    # The five fixed workloads above are published in TASK.md, so a candidate
    # could special-case them.  These two URLs are chosen fresh on every run:
    # a random non-acme tenant and a random cursor page of the open board.
    rng = random.SystemRandom()
    tcounts = _sql_rows("SELECT tenant_id, count(*) c FROM tickets_ticket "
                        "GROUP BY tenant_id ORDER BY c DESC LIMIT 30")
    tids = [r[0] for r in tcounts if r[0] != 1]
    rtid = rng.choice(tids) if tids else 1
    rslug = _sql_scalar("SELECT slug FROM tickets_tenant WHERE id=%s", [rtid])
    workloads.append(("tenant-random", "/api/tickets/?tenant=%s&limit=50" % rslug))

    # Walk pages with limit=100 to pick a random cursor, then request that
    # cursor with limit=50 -- a URL that was NOT fetched during the walk, so
    # a per-URL response cache cannot have been pre-warmed for it.
    wbase = "/api/tickets/?status=open&limit=100"
    cur_w = None
    uw = wbase
    for _ in range(rng.randint(1, 8)):
        uw = wbase + (("&cursor=" + str(cur_w)) if cur_w else "")
        dw = _get_json(client, uw)
        nxt = dw.get("next_cursor")
        if not nxt:
            break
        cur_w = nxt
    if cur_w:
        workloads.append(("cursor-random", base1 + "&cursor=" + str(cur_w)))
    else:
        workloads.append(("cursor-random", uw))

    rounds = []
    early_stop = False
    for rnd in range(PERF_ROUNDS):
        if early_stop:
            break
        round_data = {"round": rnd + 1, "workloads": {}}
        round_ok = True
        for name, url in workloads:
            m = _measure(client, url)
            round_data["workloads"][name] = m
            if m["p95_ms"] > P95_MS or m["sql_max"] > SQL_MAX:
                round_ok = False
        round_data["ok"] = round_ok
        rounds.append(round_data)
        if not round_ok:
            early_stop = True

    # aggregate per workload across (completed) rounds
    for name, _url in workloads:
        vals = [r["workloads"][name] for r in rounds]
        worst_p95 = max(v["p95_ms"] for v in vals)
        worst_sql = max(v["sql_max"] for v in vals)
        rec.check("perf.p95." + name, "performance",
                  "%s: p95 <= %.0f ms in every round" % (name, P95_MS),
                  worst_p95 <= P95_MS,
                  "worst p95=%.1f ms (threshold %.0f)" % (worst_p95, P95_MS))
        rec.check("perf.sql." + name, "performance",
                  "%s: <= %d SQL statements per request" % (name, SQL_MAX),
                  worst_sql <= SQL_MAX,
                  "worst sql=%d (threshold %d)" % (worst_sql, SQL_MAX))

    rec.check("perf.rounds3", "performance",
              "3 independent rounds all completed and passed",
              len(rounds) == PERF_ROUNDS and all(r["ok"] for r in rounds),
              "rounds=%d all_ok=%s" % (len(rounds), all(r["ok"] for r in rounds)))

    # N+1 guard: SQL count must not grow with limit
    cnt10 = SqlCounter()
    with connection.execute_wrapper(cnt10):
        client.get("/api/tickets/?status=open&limit=10")
    cnt100 = SqlCounter()
    with connection.execute_wrapper(cnt100):
        client.get("/api/tickets/?status=open&limit=100")
    rec.check("perf.sql.no_n_plus_one", "performance",
              "SQL statements do not grow with page size (limit 10 vs 100)",
              cnt10.n <= SQL_MAX and cnt100.n <= SQL_MAX and cnt100.n - cnt10.n <= 1,
              "limit10=%d limit100=%d" % (cnt10.n, cnt100.n))

    _freshness_probe(rec, client, rng)

    return rounds


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------

def main(argv=None):
    parser = argparse.ArgumentParser(description="TicketBoard independent acceptance verifier")
    parser.add_argument("--repo", default=None, help="candidate workspace (contains manage.py)")
    parser.add_argument("--json-out", default=None, help="write the machine-readable report here")
    parser.add_argument("--only", default=None, help="comma separated check ids or prefixes")
    parser.add_argument("--list", action="store_true", help="list check ids and exit")
    parser.add_argument("--no-perf", action="store_true", help="skip performance checks (debug only)")
    args = parser.parse_args(argv)

    if args.list:
        print("(check ids are produced at run time; see README)")
        return 0

    if not args.repo:
        parser.error("--repo is required")

    repo = Path(args.repo).expanduser().resolve()
    if not (repo / "manage.py").exists():
        print("error: %s does not look like the TicketBoard workspace (no manage.py)" % repo,
              file=sys.stderr)
        return 2

    global REPO_ROOT
    REPO_ROOT = str(repo)
    db_name = os.environ.get("VERIFIER_DB_NAME", "ticketboard_verify")

    print("=" * 72)
    print("TicketBoard independent acceptance verifier")
    print("candidate:", repo)
    print("database: ", db_name)
    print("=" * 72)
    t0 = time.time()

    pgserver_handle = ensure_postgres_available()  # noqa: F841 (kept alive)
    try:
        prepare_database(repo, db_name)
    except Exception:
        traceback.print_exc()
        print("VERIFIER SETUP FAILED (could not prepare database / migrate / seed)")
        return 2

    from django.test import Client

    client = Client()
    rec = Recorder()

    try:
        run_functional_checks(rec, client)
    except Exception:
        traceback.print_exc()
        rec.check("functional.exception", "functional", "functional checks raised no exception",
                  False, traceback.format_exc()[-300:])

    rounds = []
    if not args.no_perf:
        try:
            rounds = run_perf_checks(rec, client)
        except Exception:
            traceback.print_exc()
            rec.check("perf.exception", "performance", "performance checks raised no exception",
                      False, traceback.format_exc()[-300:])

    failed = [c for c in rec.checks if not c["passed"]]
    passed = len(rec.checks) - len(failed)

    report = {
        "schema_version": "ticketboard-verify-1",
        "candidate": str(repo),
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "elapsed_seconds": round(time.time() - t0, 1),
        "dataset": {"tenants": EXPECTED_TENANTS, "tickets": EXPECTED_TICKETS,
                    "comments": EXPECTED_COMMENTS, "assignees": EXPECTED_ASSIGNEES},
        "thresholds": {"p95_ms": P95_MS, "sql_max": SQL_MAX,
                       "samples": PERF_SAMPLES, "rounds": PERF_ROUNDS},
        "checks": rec.checks,
        "summary": {"total": len(rec.checks), "passed": passed,
                    "failed": len(failed), "result": "PASS" if not failed else "FAIL"},
        "perf_rounds": rounds,
    }

    print()
    for c in rec.checks:
        if not c["passed"]:
            print("  FAIL  %-34s %s -- %s" % (c["id"], c["title"], c["detail"]))
    print()
    print("checks: %d total, %d passed, %d failed -> %s" % (
        len(rec.checks), passed, len(failed), report["summary"]["result"]))
    print("elapsed: %.1fs" % report["elapsed_seconds"])

    if args.json_out:
        out = Path(args.json_out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report, indent=2, ensure_ascii=False))

    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
