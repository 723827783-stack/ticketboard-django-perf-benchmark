# TicketBoard independent acceptance verifier

`verify.py` is the authority for acceptance. It is deliberately black-box:

* it exercises the candidate only through its documented HTTP API
  (`GET /api/tickets/`, `/api/tickets/<id>/`, `/api/stats/`) using Django's
  test client;
* expectations come from direct SQL against the documented table names
  (`tickets_tenant`, `tickets_assignee`, `tickets_ticket`, `tickets_comment`);
* it never imports the candidate's views/serializers and never reads or runs
  the candidate's own tests.

## What it does

1. Drops/creates a fresh database (`VERIFIER_DB_NAME`, default
   `ticketboard_verify`), runs the candidate's `manage.py migrate`, then
   `manage.py seed_tickets` (canonical 2,000 tenants / 60,000 tickets /
   148,908 comments / 4,000 assignees, seed 20261225) and `ANALYZE`.
2. Runs 52 functional/correctness/regression checks (41 functional + 11 correctness + 4 regression): response shape/types/timestamps,
   default limit and bounds, ordering vs SQL, filters (status / priority /
   assignee / tenant / q / combined), error codes (400/404/405), count
   semantics, full cursor walk (a 973-row filter: every row exactly once, in
   the SQL order, last `next_cursor` null, deterministic pages, no overlap),
   detail shape and comment ordering, null-assignee handling, stats
   consistency, dataset integrity.
3. Runs the performance gate: five fixed workloads + two randomised workloads
   (a random non-acme tenant, a random cursor page) × (2 warm-ups + 20 timed
   requests) × 3 independent rounds; p95 ≤ 250 ms and ≤ 6 SQL statements per
   request (counted with a Django `execute_wrapper`, not `connection.queries`
   which is capped at 9,000 entries); plus a "SQL count does not grow with
   limit" N+1 guard (limit 10 vs 100) and a response-freshness probe (after a
   SQL UPDATE the same list URL must return the new title → catches a per-URL
   response cache).
4. Writes a machine-readable report; exit code 0 = PASS, 1 = FAIL,
   2 = setup error.

Total: **73 checks** (41 functional + 12 correctness + 4 regression + 16 performance).

## Usage

```bash
# export PGHOST etc. first (e.g. eval "$(python initial/scripts/dev_postgres.py --export)")
python verifier/verify.py --repo initial --json-out /tmp/report-initial.json
python verifier/verify.py --repo /tmp/cand-ref --json-out /tmp/report-ref.json
python verifier/verify_perf.py --repo initial        # performance gate only
```

`scripts/run_matrix.py` drives `verify.py` across all cases (baseline,
reference, variants, incomplete and cheating patches); see `matrix.md`.
