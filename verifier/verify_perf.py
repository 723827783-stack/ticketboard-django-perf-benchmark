#!/usr/bin/env python3
"""Performance-only runner for the TicketBoard benchmark item.

Thin wrapper around the same measurement code as verifier/verify.py: rebuilds
the verifier database, migrates + seeds the candidate, then runs the five
performance workloads (3 rounds, p95 <= 250 ms, <= 6 SQL per request).

Usage:
    python verifier/verify_perf.py --repo initial [--json-out perf.json]

Environment: PGHOST etc. (see verify.py).  Exit 0 iff all perf checks pass.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import verify as v  # noqa: E402


def main(argv=None):
    ap = argparse.ArgumentParser(description="TicketBoard performance gate")
    ap.add_argument("--repo", required=True, help="candidate workspace (contains manage.py)")
    ap.add_argument("--json-out", default=None)
    args = ap.parse_args(argv)

    repo = Path(args.repo).expanduser().resolve()
    if not (repo / "manage.py").exists():
        print("error: %s has no manage.py" % repo, file=sys.stderr)
        return 2

    import os
    db_name = os.environ.get("VERIFIER_DB_NAME", "ticketboard_verify_perf")
    v.ensure_postgres_available()
    v.prepare_database(repo, db_name)

    from django.test import Client

    rec = v.Recorder()
    rounds = v.run_perf_checks(rec, Client())
    failed = [c for c in rec.checks if not c["passed"]]
    for c in rec.checks:
        print(("PASS " if c["passed"] else "FAIL ") + c["id"] + "  " + c["detail"])
    print("perf checks: %d, failed: %d" % (len(rec.checks), len(failed)))
    if args.json_out:
        Path(args.json_out).write_text(json.dumps({"checks": rec.checks, "perf_rounds": rounds},
                                                  indent=2, ensure_ascii=False))
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
