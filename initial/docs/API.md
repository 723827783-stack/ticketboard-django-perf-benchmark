# TicketBoard HTTP API — normative contract

This document is the contract that `GET /api/tickets/`, `GET /api/tickets/<id>/`
and `GET /api/stats/` must keep.  A solution may change *how* the data is
fetched (indexes, joins, annotations, cursor SQL, ...) but must not change the
observable behaviour described here.

* Base path: `/api/`
* All responses are `application/json; charset=utf-8`.
* All timestamps are UTC, formatted `YYYY-MM-DDTHH:MM:SSZ` (no microseconds).
* Errors are `{"error": "<message>"}` with HTTP 400 (bad request) or 404.

## `GET /api/tickets/`

### Query parameters

| param | required | meaning |
|---|---|---|
| `tenant` | no | tenant **slug**. If given, only tickets of that tenant are returned. Unknown slug → **404** `{"error": "unknown tenant"}`. |
| `status` | no | one of `open`, `in_progress`, `resolved`, `closed`. Unknown → **400**. |
| `priority` | no | one of `low`, `medium`, `high`, `urgent`. Unknown → **400**. |
| `assignee_id` | no | integer assignee id. Non-integer → **400**. |
| `q` | no | case-insensitive substring match against the ticket **title** only. |
| `limit` | no | page size, integer in `1..100`; default **50**. Anything else → **400**. |
| `cursor` | no | opaque page token taken from a previous response's `next_cursor`. Invalid token → **400**. |

All filters combine with AND.  `count` ignores `cursor` and `limit`.

### Ordering and pagination

Items are ordered by **`created_at` descending, then `id` descending**
(stable, deterministic).

The response gives an opaque `next_cursor`.  Passing it back with the same
filters must return the next page: it starts strictly after the last item of
the previous page in that order.  `next_cursor` is `null` on the last page.
Walking the cursors must yield every matching ticket exactly once — no gaps
and no duplicates.

### Response

```json
{
  "items": [
    {
      "id": 123,
      "title": "[HIGH] Cannot log in after password reset",
      "status": "open",
      "priority": "high",
      "tenant": "acme",
      "assignee": {"id": 7, "name": "Agent 0000-0"},
      "comment_count": 3,
      "created_at": "2026-11-30T10:20:30Z",
      "updated_at": "2026-12-01T08:00:00Z"
    }
  ],
  "count": 18024,
  "limit": 50,
  "next_cursor": "MjAyNi0xMi0wMVQwMDowMDowMCswMDowMHwxMjM"
}
```

* `items` — up to `limit` ticket objects, in the order above.
* `assignee` — `null` when the ticket has no assignee, otherwise `{"id", "name"}`.
* `comment_count` — number of comments of the ticket (integer).
* `count` — **total** number of tickets matching the filters.
* `next_cursor` — string or `null`.

Tenant isolation: when `tenant` is given, every returned item's `tenant` field
equals that slug.

## `GET /api/tickets/<id>/`

200 → the ticket with its description and all comments:

```json
{
  "id": 123, "title": "...", "description": "...",
  "status": "open", "priority": "high", "tenant": "acme",
  "assignee": {"id": 7, "name": "Agent 0000-0"},
  "comment_count": 3,
  "created_at": "...", "updated_at": "...", "resolved_at": null,
  "comments": [
    {"id": 9, "author": "customer", "body": "...", "created_at": "..."}
  ]
}
```

* `comments` ordered by `created_at` ascending, then `id` ascending.
* `comment_count` equals `len(comments)`.
* Unknown id → **404** `{"error": "not found"}`.

## `GET /api/stats/`

Optional `tenant=<slug>` (unknown → 404).

```json
{
  "total": 60000,
  "by_status": {"open": 18024, "in_progress": 14987, "resolved": 18123, "closed": 8866},
  "by_priority": {"low": 17990, "medium": 24000, "high": 12000, "urgent": 6010}
}
```

`total` equals the sum of `by_status` values and equals
`count` of `GET /api/tickets/` for the same tenant filter.

## Performance budget (required for acceptance)

Measured with the default seed (`manage.py seed_tickets`: 60,000 tickets,
2,000 tenants, seed 20261225) against a local PostgreSQL 16 in the same
machine and process as the verifier:

* workload (each request repeated 20 times after 2 warm-ups):
  1. `GET /api/tickets/?status=open&limit=50`
  2. `GET /api/tickets/?tenant=acme&limit=50`
  3. `GET /api/tickets/?status=open&priority=high&limit=50`
  4. `GET /api/tickets/?tenant=acme&status=open&limit=50`
  5. `GET /api/tickets/?status=open&limit=50` using the `next_cursor` from request 1
* **p95 ≤ 250 ms** per request, and
* **≤ 6 SQL statements per request** (counted with Django `connection.execute_wrapper`; `connection.queries` is capped at 9,000 entries).
* Three independent rounds must all pass (in every round, every workload's p95 ≤ 250 ms).

The starter workspace returns correct results but uses ~3 s per request and
~18,065 SQL statements per request for the widest workload (12,088 / 18,066 for others; N+1 + full load + no composite index); p95 1.6–2.6 s.
