"""TicketBoard read API (starter workspace).

The normative HTTP contract is documented in ``docs/API.md``.
"""
from __future__ import annotations

import base64
import binascii
from datetime import datetime, timezone

from django.http import JsonResponse
from django.views.decorators.http import require_GET

from tickets.models import Tenant, Ticket

LIMIT_DEFAULT = 50
LIMIT_MAX = 100

VALID_STATUS = {"open", "in_progress", "resolved", "closed"}
VALID_PRIORITY = {"low", "medium", "high", "urgent"}


def _iso(dt) -> str | None:
    if dt is None:
        return None
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _error(message: str, status: int = 400) -> JsonResponse:
    return JsonResponse({"error": message}, status=status)


def _encode_cursor(created_at: datetime, pk: int) -> str:
    raw = f"{created_at.astimezone(timezone.utc).isoformat()}|{pk}"
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def _decode_cursor(token: str):
    try:
        padded = token + "=" * (-len(token) % 4)
        raw = base64.urlsafe_b64decode(padded.encode()).decode()
        ts_text, pk_text = raw.split("|", 1)
        return datetime.fromisoformat(ts_text), int(pk_text)
    except (ValueError, TypeError, binascii.Error, UnicodeDecodeError):
        return None


def _serialize_ticket(t: Ticket) -> dict:
    """Serialize one list item.

    NOTE (starter): this reads related objects lazily, one query per item.
    """
    return {
        "id": t.id,
        "title": t.title,
        "status": t.status,
        "priority": t.priority,
        "tenant": t.tenant.slug,
        "assignee": (
            {"id": t.assignee.id, "name": t.assignee.name} if t.assignee else None
        ),
        "comment_count": getattr(t, "precomputed_comment_count", None)
        if getattr(t, "precomputed_comment_count", None) is not None
        else t.comments.count(),
        "created_at": _iso(t.created_at),
        "updated_at": _iso(t.updated_at),
    }


def _parse_limit(raw):
    if raw is None:
        return LIMIT_DEFAULT, None
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return None, "limit must be an integer"
    if value < 1 or value > LIMIT_MAX:
        return None, f"limit must be between 1 and {LIMIT_MAX}"
    return value, None


def _resolve_tenant(raw):
    """Return (tenant_or_None, error_response_or_None)."""
    if raw is None:
        return None, None
    tenant = Tenant.objects.filter(slug=raw).first()
    if tenant is None:
        return None, _error("unknown tenant", 404)
    return tenant, None


@require_GET
def ticket_list(request):
    """GET /api/tickets/ -- see docs/API.md for the contract."""
    params = request.GET

    tenant, err = _resolve_tenant(params.get("tenant"))
    if err is not None:
        return err

    status = params.get("status")
    if status is not None and status not in VALID_STATUS:
        return _error("invalid status")

    priority = params.get("priority")
    if priority is not None and priority not in VALID_PRIORITY:
        return _error("invalid priority")

    assignee_raw = params.get("assignee_id")
    assignee_id = None
    if assignee_raw is not None:
        try:
            assignee_id = int(assignee_raw)
        except (TypeError, ValueError):
            return _error("assignee_id must be an integer")

    limit, err = _parse_limit(params.get("limit"))
    if err is not None:
        return _error(err)

    cursor_raw = params.get("cursor")
    cursor = None
    if cursor_raw is not None:
        cursor = _decode_cursor(cursor_raw)
        if cursor is None:
            return _error("invalid cursor")

    qs = Ticket.objects.all()
    if tenant is not None:
        qs = qs.filter(tenant=tenant)
    if status is not None:
        qs = qs.filter(status=status)
    if priority is not None:
        qs = qs.filter(priority=priority)
    if assignee_id is not None:
        qs = qs.filter(assignee_id=assignee_id)
    q = params.get("q")
    if q:
        qs = qs.filter(title__icontains=q)

    # Starter implementation: pull every matching row and do ordering and
    # pagination in Python.  Correct, but it does not scale.
    rows = list(qs)

    # Starter implementation detail: so that the serializer does not have to
    # hit the database per row, it eagerly precomputes ``comment_count`` for
    # every matching ticket (one COUNT(*) query per row) before paginating.
    for t in rows:
        t.precomputed_comment_count = t.comments.count()

    rows.sort(key=lambda t: (t.created_at, t.id), reverse=True)
    total = len(rows)

    if cursor is not None:
        cursor_ts, cursor_id = cursor
        rows = [r for r in rows if (r.created_at, r.id) < (cursor_ts, cursor_id)]

    page = rows[:limit]
    items = [_serialize_ticket(t) for t in page]

    next_cursor = None
    if page and len(rows) > limit:
        next_cursor = _encode_cursor(page[-1].created_at, page[-1].id)

    return JsonResponse(
        {"items": items, "count": total, "limit": limit, "next_cursor": next_cursor}
    )


@require_GET
def ticket_detail(request, pk: int):
    """GET /api/tickets/<id>/ -- see docs/API.md for the contract."""
    try:
        t = Ticket.objects.get(pk=pk)
    except Ticket.DoesNotExist:
        return _error("not found", 404)

    comments = list(t.comments.order_by("created_at", "id").values(
        "id", "author", "body", "created_at"
    ))
    payload = {
        "id": t.id,
        "title": t.title,
        "description": t.description,
        "status": t.status,
        "priority": t.priority,
        "tenant": t.tenant.slug,
        "assignee": (
            {"id": t.assignee.id, "name": t.assignee.name} if t.assignee else None
        ),
        "comment_count": len(comments),
        "created_at": _iso(t.created_at),
        "updated_at": _iso(t.updated_at),
        "resolved_at": _iso(t.resolved_at),
        "comments": [
            {
                "id": c["id"],
                "author": c["author"],
                "body": c["body"],
                "created_at": _iso(c["created_at"]),
            }
            for c in comments
        ],
    }
    return JsonResponse(payload)


@require_GET
def ticket_stats(request):
    """GET /api/stats/ -- counts by status and priority (optionally per tenant)."""
    tenant, err = _resolve_tenant(request.GET.get("tenant"))
    if err is not None:
        return err

    from django.db.models import Count

    qs = Ticket.objects.all()
    if tenant is not None:
        qs = qs.filter(tenant=tenant)

    by_status = {s: 0 for s in ("open", "in_progress", "resolved", "closed")}
    by_priority = {p: 0 for p in ("low", "medium", "high", "urgent")}
    for row in qs.values("status").annotate(c=Count("id")):
        by_status[row["status"]] = row["c"]
    for row in qs.values("priority").annotate(c=Count("id")):
        by_priority[row["priority"]] = row["c"]
    total = sum(by_status.values())
    return JsonResponse(
        {"total": total, "by_status": by_status, "by_priority": by_priority}
    )
