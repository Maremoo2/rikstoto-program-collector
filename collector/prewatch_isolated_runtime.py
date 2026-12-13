"""Collector-local, read-only acceptance using pinned Betting TEST primitives."""
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile

from . import prewatch_release_readback as releases
from .prewatch_ready import build_ready, stamp
from .prewatch_ready_integration import prepare, verify_sources
from .prewatch_shadow_mailbox import current_archive, final_gate, final_ledger, recheck_roster

UTC = timezone.utc
APPROVAL = "COLLECTOR_TEST_PREFLIGHT_ONLY"


def require_context(env):
    expected = {
        "GITHUB_ACTIONS": "true",
        "GITHUB_REPOSITORY": releases.REPO,
        "GITHUB_REPOSITORY_ID": str(releases.REPO_ID),
        "GITHUB_REF": "refs/heads/main",
        "GITHUB_WORKFLOW_REF": releases.REPO + "/.github/workflows/prewatch-ledger-read-diagnostic.yml@refs/heads/main",
        "GITHUB_EVENT_NAME": "workflow_dispatch",
        "GITHUB_JOB": "isolated-test",
        "GITHUB_ACTOR": "Maremoo2",
        "GITHUB_ACTOR_ID": "157383570",
        "COLLECTOR_TEST_APPROVAL": APPROVAL,
    }
    if not all(env.get(key) == value for key, value in expected.items()):
        raise ValueError("COLLECTOR_TEST_CONTEXT_INVALID")


def recheck_sources(test_runtime, packet, archive, index, *, clock):
    sha = test_runtime.writer.digest(packet)
    adapted = test_runtime.adapt_ready_packet(packet, expected_packet_sha256=sha)
    cutoff = min(adapted["deadline"], adapted["start"] - timedelta(minutes=4))
    test_runtime.require(clock() < cutoff, "LIVE_CUTOFF")

    # Complete the paginated draft inventory before taking the roster and Ledger
    # observations. The final gate still measures all three on the real clock.
    archive_at = current_archive(index, clock=clock)
    test_runtime.require(clock() < cutoff, "LIVE_CUTOFF")
    roster_at = recheck_roster(packet, archive, clock=clock)
    ledger = final_ledger(packet, clock=clock)
    at = final_gate(packet, roster_at, archive_at, ledger, clock=clock)
    test_runtime.require(at < cutoff, "LIVE_CUTOFF")
    return {
        "archive_recheck_age_seconds": (at - archive_at).total_seconds(),
        "roster_recheck_age_seconds": (at - roster_at).total_seconds(),
        "ledger_recheck_age_seconds": (at - stamp(ledger["read_finished_utc"])).total_seconds(),
    }


def run(env, clock=lambda: datetime.now(UTC)):
    require_context(env)
    from hbi import phase_a_test_runtime as test_runtime

    test_id = test_runtime.target_id(env)
    production_id = env.get("PREWATCH_LEDGER_SPREADSHEET_ID", "")
    test_runtime.require(bool(production_id) and production_id != test_id
                         and bool(env.get("PREWATCH_LEDGER_ACCESS_TOKEN")),
                         "INDEPENDENT_READ_CONFIGURATION_REQUIRED")
    book = test_runtime.open_test_workbook(env)
    before = test_runtime.snapshot(book)
    try:
        with tempfile.TemporaryDirectory(prefix="collector-isolated-test-") as directory:
            run_id, diagnostic_id = env["COLLECTOR_RUN_ID"], env["GITHUB_RUN_ID"]
            feed, archive, notes, artifact_id, artifact_hash = test_runtime.verified_bridge(
                run_id, Path(directory), source_sha=env["GITHUB_SHA"],
            )
            index = json.loads((feed / "index.json").read_bytes())
            receipt = releases.readback(index, run_id, diagnostic_id, clock=clock)
            observed = stamp(index["snapshot_observed_utc"])
            verified_at = clock()
            receipt_age = (verified_at - stamp(receipt["read_finished_utc"])).total_seconds()
            test_runtime.require(0 <= receipt_age <= releases.MAX_RECEIPT_AGE, "RELEASE_RECEIPT_STALE")
            ids = verify_sources(feed, archive, notes, receipt["records"], verified_at, verified_receipt=True)
            replay = build_ready([feed], ids, clock(), replay=True)
            rejection = test_runtime.reject_replay(book, replay)
            source_at = clock()
            receipt_age = (source_at - stamp(receipt["read_finished_utc"])).total_seconds()
            test_runtime.require(0 <= receipt_age <= releases.MAX_RECEIPT_AGE, "RELEASE_RECEIPT_STALE")
            packet = prepare(feed, archive, notes, receipt["records"], source_at,
                             read_ledger=True, release_receipt=receipt)
            test_runtime.require(packet["status"] == "SOURCE_READY", "NO_ELIGIBLE_RACE")
            rechecks = recheck_sources(test_runtime, packet, archive, index, clock=clock)
            summary = {
                "status": "COLLECTOR_ISOLATED_TEST_PASS",
                "negative_replay": rejection["reason"],
                "source_preflight": "AUTHENTIC_SOURCE_RECHECKS_PASS",
                "collector_run_id": run_id,
                "diagnostic_run_id": diagnostic_id,
                "bridge_artifact_id": artifact_id,
                "bridge_sha256": artifact_hash,
                "receipt_age_seconds": receipt_age,
                "source_age_seconds": (source_at - observed).total_seconds(),
                **rechecks,
            }
    finally:
        after = test_runtime.snapshot(book)
        test_runtime.require(before == after and book.write_attempts == 0, "TEST_LEDGER_CHANGED")
        print(json.dumps({"test_ledger_before": before, "test_ledger_after": after,
                          "write_attempts": book.write_attempts, "external_rows": 0}))
    print(json.dumps(summary))


if __name__ == "__main__":
    try:
        run(os.environ)
    except Exception as exc:
        import re
        reason = str(exc)
        print(reason if re.fullmatch(r"[A-Z][A-Z0-9_]{2,100}", reason) else "COLLECTOR_TEST_FAILED_CLOSED")
        raise SystemExit(1) from None
