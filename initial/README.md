# TicketBoard — starter workspace (Django 5.2 + PostgreSQL 16)

A small multi-tenant support-ticket dashboard used for a **performance
optimisation** benchmark item.

* `docs/API.md` — the normative HTTP API contract (behaviour that must not change).
* `tickets/views.py` — the read endpoints (`GET /api/tickets/`, `/api/tickets/<id>/`, `/api/stats/`).
* `tickets/models.py` — the data model (`Tenant`, `Assignee`, `Ticket`, `Comment`).
* `tickets/management/commands/seed_tickets.py` — deterministic synthetic dataset
  (default: 2,000 tenants, 60,000 tickets, ~149k comments, seed 20261225).
* `scripts/dev_postgres.py` — optional helper that starts a throwaway
  PostgreSQL 16 server with `pgserver` (no Docker needed).
* `tests/test_api_contract.py` — visible contract tests (they pass on the starter).

## Quick start

```bash
python3.12 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt     # Django 5.2.20, psycopg 3.3.10, pgserver 0.1.4
eval "$(python scripts/dev_postgres.py --export)"           # start pgserver + export PGHOST/...
python manage.py migrate
python manage.py seed_tickets                                # ~1.5 s
python manage.py runserver 127.0.0.1:8000
curl 'http://127.0.0.1:8000/api/tickets/?status=open&limit=5'
```

If you already have PostgreSQL 16 running, just export `PGHOST`, `PGPORT`,
`PGUSER`, `PGPASSWORD`, `PGDATABASE` instead (see `settings.py`).

## Tests

```bash
python manage.py test tests -v 1
```

## The production problem

`GET /api/tickets/` is far too slow on the seeded dataset (tens of thousands
of matching tickets; ~2 s+ per request and dozens of thousands of SQL
statements per request).  See `TASK.md` at the repository root for the
assignment and the acceptance / performance budget.
