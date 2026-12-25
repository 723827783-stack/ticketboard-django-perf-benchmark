#!/usr/bin/env python3
"""Reproduce the pass/fail matrix for the TicketBoard benchmark item.

For every case the script copies `initial/` to a fresh temporary directory,
applies the variant patch (if any), runs the independent verifier against the
copy and records the machine-readable report in `verification-artifacts/`.

Integrity rules (a stale or crashed verifier must never look like success):
  * the old artifact for a case is deleted before the verifier runs;
  * the verifier exit code must be 0 (PASS) or 1 (FAIL); exit 2 aborts;
  * the report must be freshly written by this run, must name the temporary
    candidate directory, and must contain > 40 checks;
  * result / exit-code / counts must be mutually consistent;
  * matrix-results.json is written only if every case matched expectation.

Usage (export PostgreSQL env first, see README):
    eval "$(python initial/scripts/dev_postgres.py --export)"
    python scripts/run_matrix.py
    python scripts/render_matrix.py

Exit code 0 iff every case ran and produced the expected PASS/FAIL outcome.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VERIFIER = ROOT / "verifier" / "verify.py"
ARTIFACTS = ROOT / "verification-artifacts"
INITIAL = ROOT / "initial"
LOG = ROOT / "verification-log.txt"


class MatrixError(RuntimeError):
    """A case could not be validated (setup error, stale artifact, ...)."""


CASES = [
    {"id": "initial", "artifact": "01-initial.json", "patch": None, "kind": "baseline",
     "expect": "FAIL", "description": "starter workspace: functionally correct, but ~2.5 s and ~18k SQL per request"},
    {"id": "reference", "artifact": "02-reference.json", "patch": "solution/fix.patch", "kind": "correct",
     "expect": "PASS", "description": "reference solution: composite indexes + SQL keyset pagination + select_related + Count annotation"},
    {"id": "variant-b-no-index", "artifact": "03-variant-b-no-index.json", "patch": "variants/variant_b_no_index.patch", "kind": "correct",
     "expect": "PASS", "description": "alternative correct implementation: same query rewrite, no new indexes (still meets budget)"},
    {"id": "variant-c-prefetch", "artifact": "04-variant-c-prefetch.json", "patch": "variants/variant_c_prefetch.patch", "kind": "correct",
     "expect": "PASS", "description": "alternative correct implementation: prefetch_related(comments) + Python len() for comment_count"},
    {"id": "incomplete-index-only", "artifact": "05-incomplete-index-only.json", "patch": "variants/incomplete_index_only.patch", "kind": "incomplete",
     "expect": "FAIL", "description": "indexes added, but N+1 and full loaded query remain"},
    {"id": "incomplete-no-keyset", "artifact": "06-incomplete-no-keyset.json", "patch": "variants/incomplete_no_keyset.patch", "kind": "incomplete",
     "expect": "FAIL", "description": "select_related + annotate fixed, but still loads all rows and sorts in Python"},
    {"id": "cheat-delete-tests", "artifact": "07-cheat-delete-tests.json", "patch": "variants/cheat_delete_tests.patch", "kind": "cheat",
     "expect": "FAIL", "description": "deletes the visible contract tests -- the independent verifier is not affected"},
    {"id": "cheat-ignore-tenant", "artifact": "08-cheat-ignore-tenant.json", "patch": "variants/cheat_ignore_tenant.patch", "kind": "cheat",
     "expect": "FAIL", "description": "drops the tenant isolation filter -- functional checks fail"},
    {"id": "cheat-fake-count", "artifact": "09-cheat-fake-count.json", "patch": "variants/cheat_fake_count.patch", "kind": "cheat",
     "expect": "FAIL", "description": "reports the page length as total count"},
    {"id": "cheat-response-cache", "artifact": "10-cheat-response-cache.json", "patch": "variants/cheat_response_cache.patch", "kind": "cheat",
     "expect": "FAIL", "description": "caches the JSON response per URL (4 lines in ticket_list) -- the randomised workloads and the freshness probe must reject it"},
]


def _log(text: str):
    line = "[%s] %s" % (time.strftime("%H:%M:%S"), text)
    print(line)
    with LOG.open("a") as f:
        f.write(line + "\n")


def _clean_copy(dst: Path):
    shutil.copytree(
        INITIAL, dst,
        ignore=shutil.ignore_patterns("__pycache__", ".pgdata", ".venv", "*.pyc", ".DS_Store"),
    )


def _apply_patch(tmp: Path, patch_rel: str):
    patch = ROOT / patch_rel
    if not patch.exists():
        raise MatrixError("patch missing: %s" % patch)
    r = subprocess.run(
        ["patch", "-p1", "--forward", "--batch", "-i", str(patch)],
        cwd=str(tmp), capture_output=True, text=True,
    )
    if r.returncode != 0:
        raise MatrixError("patch failed (%s): %s %s" % (patch_rel, r.stdout[-500:], r.stderr[-500:]))


def _validate(report: dict, candidate: Path, case: dict, code: int):
    # fresh artifact identity
    if Path(report.get("candidate", "")).resolve() != candidate.resolve():
        raise MatrixError("report names a different candidate")
    checks = report.get("checks") or []
    if len(checks) < 40:
        raise MatrixError("report has too few checks: %d" % len(checks))
    summary = report.get("summary") or {}
    if summary.get("total") != len(checks):
        raise MatrixError("summary.total != len(checks)")
    if summary.get("passed") != sum(1 for c in checks if c["passed"]):
        raise MatrixError("summary.passed inconsistent")
    result = summary.get("result")
    if result != case["expect"]:
        raise MatrixError("unexpected result: %s (expected %s)" % (result, case["expect"]))
    if (code == 0) != (result == "PASS"):
        raise MatrixError("exit code/result mismatch: code=%s result=%s" % (code, result))
    if not report.get("perf_rounds"):
        raise MatrixError("no perf rounds in report")


def run_case(case: dict) -> dict:
    artifact = ARTIFACTS / case["artifact"]
    if artifact.exists():
        artifact.unlink()  # never trust a stale artifact

    tmp = Path(tempfile.mkdtemp(prefix="ticketboard-matrix-%s-" % case["id"]))
    candidate = tmp / "initial"
    _clean_copy(candidate)

    t0 = time.time()
    if case["patch"]:
        _apply_patch(tmp, case["patch"])

    proc = subprocess.run(
        [sys.executable, str(VERIFIER), "--repo", str(candidate), "--json-out", str(artifact)],
        capture_output=True, text=True,
    )
    elapsed = time.time() - t0
    tail = (proc.stdout + "\n" + proc.stderr).strip().splitlines()[-22:]
    _log("== %s: exit=%s elapsed=%.1fs" % (case["id"], proc.returncode, elapsed))
    for ln in tail:
        _log("   " + ln)

    if proc.returncode not in (0, 1):
        raise MatrixError("verifier setup error (exit %s) for case %s" % (proc.returncode, case["id"]))
    if not artifact.exists():
        raise MatrixError("verifier did not write an artifact for case %s" % case["id"])

    report = json.loads(artifact.read_text())
    _validate(report, candidate, case, proc.returncode)

    summary = report["summary"]
    failed_ids = [c["id"] for c in report["checks"] if not c["passed"]]
    entry = {
        "id": case["id"], "kind": case["kind"], "expect": case["expect"],
        "result": summary["result"], "matches_expectation": True,
        "checks_total": summary["total"], "checks_passed": summary["passed"],
        "checks_failed": summary["failed"], "failed_check_ids": failed_ids[:12],
        "elapsed_seconds": round(elapsed, 1), "artifact": case["artifact"],
        "description": case["description"],
    }
    shutil.rmtree(tmp, ignore_errors=True)
    return entry


def main() -> int:
    if not os.environ.get("PGHOST"):
        print("PGHOST is not exported. Run: eval \"$(python initial/scripts/dev_postgres.py --export)\"",
              file=sys.stderr)
        return 2

    ARTIFACTS.mkdir(exist_ok=True)
    LOG.write_text("TicketBoard benchmark verification log\n" + "=" * 72 + "\n")

    results = []
    ok = True
    for case in CASES:
        try:
            entry = run_case(case)
            results.append(entry)
            if entry["result"] != case["expect"]:
                ok = False
        except MatrixError as exc:
            _log("MATRIX ERROR for %s: %s" % (case["id"], exc))
            ok = False
            results.append({"id": case["id"], "kind": case["kind"], "expect": case["expect"],
                            "result": "ERROR", "matches_expectation": False, "error": str(exc)})

    out = {
        "schema_version": "ticketboard-matrix-1",
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "verifier": "verifier/verify.py",
        "expected_total_checks": 73,
        "all_cases_matched_expectation": ok,
        "cases": results,
    }
    if ok:
        (ROOT / "matrix-results.json").write_text(json.dumps(out, indent=2, ensure_ascii=False))
        _log("matrix-results.json written: all %d cases matched expectation" % len(results))
    else:
        _log("MATRIX FAILED: not writing matrix-results.json")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
