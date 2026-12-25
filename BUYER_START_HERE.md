# Buyer start here — ClawHunt #18957 · TicketBoard

**What this is.** A complete, original, synthetic **Django 5.2 + PostgreSQL 16
performance-optimisation** benchmark item: solver prompt, runnable starter
workspace, reference fix, independent verifier, 10-case pass/fail matrix and
full evidence. Repository: https://github.com/723827783-stack/ticketboard-django-perf-benchmark

**Current code / verifier commit:** `4c73415fbbd8572b6a5ada70b437b27766bfc864`
(`git rev-parse HEAD`; this `BUYER_START_HERE.md` was added by a later
docs-only commit — `git log -1 -- BUYER_START_HERE.md`).

> **Note on versions.** The ClawHunt delivery record / `delivery_check` was
> recorded at submission time (2026-12-25 22:12 CST) against `bd73c34…`, which
> had 68 checks. After submission the repo was hardened (75 checks; see
> [What changed after submission](#what-changed-after-submission)). Everything
> below describes the current commit, not `bd73c34…`.

## The 5 acceptance criteria → where to look

| # | Criterion | Evidence (current commit) |
|---|---|---|
| 1 | 完整题包：任务说明、初始 workspace、参考解、verifier 齐全 | `PROMPT.md` (solver-facing, no answer), `TASK.md` (design notes), `initial/` (starter, runnable), `solution/fix.patch`, `verifier/verify.py` |
| 2 | 环境能独立启动并稳定复现 | `initial/requirements*.txt` pinned; `initial/scripts/dev_postgres.py` starts a bundled PostgreSQL 16 via `pgserver`; deterministic seed `20261225`; `matrix.md` 10/10 matched; `verification-artifacts/01–10`; `verification-log.txt` |
| 3 | verifier 独立设计复核，覆盖功能与回归，含正确性检查，适用时含性能 | 75 checks: 43 functional + 12 correctness + 4 regression + 16 performance. Design/fix records: `reviews/review-2026-12-25.md`, `reviews/HARDENING_2026-12-26.md`. **Honest caveat:** those reviews are by independent AI reviewer subagents, **not** a named human engineer (see Known limitations). |
| 4 | 不完整实现与规避测试不通过；不同正确实现均通过 | `matrix.md` / `matrix-results.json`: `initial` **FAIL 60/75**; `reference` **PASS 75/75**; `variant-b-no-index` **PASS**; `variant-c-prefetch` **PASS**; 2 incomplete **FAIL**; 4 cheats **FAIL** (`cheat-delete-tests`, `cheat-ignore-tenant`, `cheat-fake-count`, `cheat-response-cache` 73/75) |
| 5 | 附来源与授权说明 | `LICENSE` (MIT), `justification.md`, `source-manifest.json` (48 files, SHA-256), `verify_sources.py` → OK, synthetic data only |

Read first if you only have two minutes: **`matrix.md`** (one table),
**`reviews/HARDENING_2026-12-26.md`** (what was wrong and what was fixed),
**`verification-artifacts/02-reference.json`** (the reference PASS, 75/75).

## Reproduce in 3 commands (clean clone; Python 3.12, network for pip)

```bash
python3.12 -m venv .venv && . .venv/bin/activate && pip install -r initial/requirements.txt -r initial/requirements-dev.txt
(cd initial && eval "$(python scripts/dev_postgres.py --export)" && python manage.py migrate && python manage.py seed_tickets && python manage.py test tests)
python verifier/verify.py --repo initial --json-out /tmp/report.json
```

- Expected with the starter: `checks: 75 total, 60 passed, 15 failed -> FAIL`
  (the 15 failures are the performance gate).
- Reference: copy `initial` to a temp dir, `patch -p2 < solution/fix.patch`
  there, run `python verifier/verify.py --repo <temp>/initial`
  → `75 total, 75 passed -> PASS`. Full matrix: `python scripts/run_matrix.py`
  (≈ 10–15 min).
- The 24 visible tests print `OK`; the verifier recreates its own
  `ticketboard_verify` database and seeds it itself.

## What changed after submission

`bd73c34` (22:12 CST, 68 checks) → **`4c73415`** (75 checks). See
`reviews/HARDENING_2026-12-26.md` for the full record; the substance:

- **A real verifier hole was found and closed.** An unmodified starter plus
  ~4 lines of per-URL response caching scored 67/68 on the old verifier (only
  `perf.sql.no_n_plus_one` failed; pre-warming its two URLs made it 68/68).
  Fixes: 2 **runtime-randomised workloads** (`tenant-random`, `cursor-random`),
  a **freshness probe** (`perf.response_fresh_after_db_change`: SQL `UPDATE`
  then re-GET the same URL, must reflect the new value), and a new negative
  control **`cheat-response-cache`** (case 10, FAIL 73/75).
- **De-leaked the solver surface**: `PROMPT.md` now contains no root cause or
  solution; `TASK.md` keeps the design notes; starter hint comments were
  removed.
- **Minimal board page added**: `GET /api/board/` (HTML table + `fetch()` +
  cursor "load more") and 2 page checks (`page.board.200`,
  `page.board.calls_api`) — partly addresses the "全栈" wording; it is still
  fundamentally a backend/API performance task.
- **Numbers corrected everywhere** (check count 75, p95 ranges, SQL-count
  method = `connection.execute_wrapper` not `connection.queries`) and
  `verify_sources.py` manifest regenerated.

## Known limitations (please judge these, not a sales line)

- **Criterion 3, "由工程师独立设计复核":** the review records are by
  independent **AI subagent** reviewers, not a named human engineer. No human
  engineer sign-off is claimed; `justification.md` §5 says so too.
- **"全栈 / 用户轨迹 / 困难":** this is a backend/API performance task with a
  minimal HTML board page added; there is **no multi-turn user trajectory**;
  "hard" difficulty is a judgement call (the reference fix is a well-known
  Django pattern, though the verifier has 75 checks and four adversarial cases).
- **Performance is hardware-dependent**: thresholds are p95 ≤ 250 ms and
  ≤ 6 SQL per request on the fixed dataset. Reference is 16.5–61.4 ms worst;
  `incomplete-no-keyset` fails at 276.7–281.0 ms (only ~10–12 % over budget),
  so on a much faster machine that particular negative control could flip.
- **Scope**: read path only — no concurrent writes, auth, or multi-worker WSGI
  benchmarking.
- **Dataset**: 100 % synthetic, deterministic (seed 20261225), 2,000 tenants /
  60,000 tickets / 148,908 comments / 4,000 assignees; no real data.

## One-command integrity check

```bash
python verify_sources.py     # 48 files SHA-256 match, MIT license, secret scan 0 findings
```
