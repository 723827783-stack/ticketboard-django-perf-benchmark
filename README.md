# TicketBoard — Django + PostgreSQL 性能优化 benchmark item

A complete, reproducible **performance-optimisation benchmark item**: a
multi-tenant support-ticket dashboard whose list endpoint is functionally
correct but ~2.5 s and ~18k SQL statements per request on the seeded dataset.

Built for **ClawHunt #18957** — `B5 性能优化 · Django + Postgres · 困难 · #09944`.
Mit licence, 100 % synthetic data.

| What | Where |
|---|---|
| Task statement, constraints, acceptance criteria, run commands | [`TASK.md`](TASK.md) |
| Starter workspace (buggy/slow baseline, Django 5.2 + PostgreSQL 16) | [`initial/`](initial/) |
| Normative HTTP contract (behaviour that must not change) | [`initial/docs/API.md`](initial/docs/API.md) |
| Reference solution patch (applies to `initial/`) | [`solution/fix.patch`](solution/fix.patch) |
| Independent acceptance verifier — 75 checks, black-box HTTP + SQL | [`verifier/verify.py`](verifier/verify.py) · [`verifier/verify_perf.py`](verifier/verify_perf.py) |
| Pass/fail result matrix | [`matrix.md`](matrix.md) · [`matrix-results.json`](matrix-results.json) |
| Raw per-case reports / run log | [`verification-artifacts/`](verification-artifacts/) · [`verification-log.txt`](verification-log.txt) |
| Alternate solutions, incomplete and cheating variants | [`variants/`](variants/) |
| Provenance, licensing, design rationale | [`justification.md`](justification.md) · [`source-manifest.json`](source-manifest.json) · [`verify_sources.py`](verify_sources.py) |
| Independent design review record | [`reviews/review-2026-12-25.md`](reviews/review-2026-12-25.md) |

## Quick start

```bash
python3.12 -m venv .venv && . .venv/bin/activate
pip install -r initial/requirements.txt -r initial/requirements-dev.txt   # Django 5.2.20, psycopg 3.3.10, pgserver 0.1.4
cd initial
eval "$(python scripts/dev_postgres.py --export)"
python manage.py migrate
python manage.py seed_tickets          # 2000 tenants, 60000 tickets, 148908 comments, seed 20261225
python manage.py test tests            # 24 visible contract tests -> OK
```

Run the independent verifier on any candidate workspace:

```bash
python verifier/verify.py --repo initial --json-out /tmp/report.json
```

Run the whole matrix again (≈ 10–15 min; writes artifacts + matrix):

```bash
python scripts/run_matrix.py && python scripts/render_matrix.py
```

## What the item tests

* **Functional contract** — filters, ordering, cursor pagination (no gaps/dupes,
  full walk), `count` semantics, item/detail schema, tenant isolation, errors,
  stats consistency.  (`GET /api/tickets/`, `/api/tickets/<id>/`, `/api/stats/`)
* **Correctness** — cursor walk equals the SQL ordering; tenant isolation holds.
* **Performance** — p95 ≤ 250 ms and ≤ 6 SQL statements per request on 5 fixed
  workloads, after warm-up, 20 samples, 3 independent rounds.
* **Anti-cheat** — the independent verifier is not the candidate's tests:
  deleting visible tests, hard-coding counts or dropping tenant filters all FAIL.

## Matrix in one line

| case | kind | expected |
|---|---|---|
| `initial` | baseline | **FAIL** (functional ok, perf fails: ~2.5 s / ~18k SQL) |
| `reference` | correct | **PASS** (p95 16.5–61.4 ms (worst 61.4), SQL 2–3) |
| `variant-b-no-index` | correct alternative | **PASS** (same query rewrite, no new indexes) |
| `variant-c-prefetch` | correct alternative | **PASS** (prefetch_related + len for comment_count) |
| `incomplete-index-only` | incomplete | **FAIL** |
| `incomplete-no-keyset` | incomplete | **FAIL** |
| `cheat-delete-tests` | cheat | **FAIL** |
| `cheat-ignore-tenant` | cheat | **FAIL** |
| `cheat-fake-count` | cheat | **FAIL** |

See [`matrix.md`](matrix.md) for check counts, failed check ids and the perf table.

## License / provenance

MIT. All code, docs and data are original and synthetic (no real customer data,
credentials or personal information). See [`justification.md`](justification.md).
