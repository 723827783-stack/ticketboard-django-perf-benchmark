# Adversarial self-review and verifier hardening — 2026-12-26

After the 22:12 submission, an adversarial "hostile buyer" review was run against
the delivered kit (independent reviewer subagent, read-only).  It found a real
hole in the verifier and several doc inaccuracies.  This note records what was
found and how it was fixed in commits `afbaab4` (verifier hardening), `4fee1a4`
(minimal board page), `62da829` (doc numbers) and the follow-ups `75495d35`
(docs cleanup) / `4c73415` (cursor-random workload).

## The hole (reproduced before the fix)

Starting from the unmodified `initial/` starter, adding ~4 lines that memoise the
JSON response per request URL (no query change at all) made the old verifier
report **67/68 PASS** (only `perf.sql.no_n_plus_one` failed; pre-warming the two
guard URLs made it 68/68).  So an implementation that did **no optimisation at
all** could pass criterion 4's "evasion must fail" requirement.

## Fixes in `verifier/verify.py`

* **Randomised workloads**: every run picks two fresh URLs from the database —
  a random non-acme tenant (`tenant-random`) and a random cursor page of the
  open board (`cursor-random`).  A lookup table that only hard-codes the five
  published workloads cannot pass them.
* **Response-freshness probe** (`perf.response_fresh_after_db_change`): the
  verifier UPDATEs the title of the first open ticket via SQL and re-GETs the
  same list URL; the response must show the new title (then restores it).  A
  per-URL response cache returns the stale value and fails.
* **New negative control** `cheat-response-cache` (`variants/cheat_response_cache.patch`,
  case 10): the response-cache cheat now gets **73/75 FAIL** (the two failing
  checks are `perf.sql.no_n_plus_one` and `perf.response_fresh_after_db_change`;
  see `verification-artifacts/10-cheat-response-cache.json`).
* **Board page checks** (`page.board.200`, `page.board.calls_api`): the starter
  now ships a minimal HTML page (`GET /api/board/`) that drives `/api/tickets/`
  via fetch() + cursor "load more".
* Check total: **75** (43 functional + 12 correctness + 4 regression + 16 performance).

## Other corrections (same round)

* De-leaked the solver surface: new `PROMPT.md` (no root cause, no solution);
  `TASK.md` keeps design notes but no longer spells out the answer; starter
  comments that named the root cause were removed.
* Numbers: reference p95 is 16.5–61.4 ms (worst 61.4) over the recorded rounds;
  check counts / matrix counts were wrong in several docs and are now aligned.
* `initial/docs/API.md`: SQL counting uses `connection.execute_wrapper`
  (not `connection.queries`), "every round's p95 ≤ 250 ms", and the starter's
  actual numbers (18,065 SQL etc.) instead of "~100+".

## Remaining known limitations (unchanged, documented in justification.md)

* No human-engineer sign-off: the independent review record is an AI reviewer
  subagent, not a named human engineer.
* The task is a backend/API performance task (plus the minimal board page);
  it has no multi-turn "user trajectory"; its difficulty is a judgement call.
