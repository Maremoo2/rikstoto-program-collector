"""Owner-bound Collector-local entry for one positive isolated Phase A TEST batch."""
import base64
import json
import os
import re
import tempfile
import zipfile
import zlib
from datetime import datetime, timezone
from pathlib import Path

from . import prewatch_release_readback as releases
from .prewatch_ready import digest as source_digest, transport_projection, validate_race
from .prewatch_ready_integration import check_live_packet, verify_sources
from .prewatch_shadow_mailbox import current_archive, final_gate, final_ledger, recheck_roster

UTC = timezone.utc
APPROVAL = "ONE_ATOMIC_PHASE_A_TEST_ONLY"
SCOPE = "https://www.googleapis.com/auth/spreadsheets"


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def approved_input(env, digest):
    expected = {
        "GITHUB_ACTIONS": "true",
        "GITHUB_REPOSITORY": releases.REPO,
        "GITHUB_REPOSITORY_ID": str(releases.REPO_ID),
        "GITHUB_REF": "refs/heads/main",
        "GITHUB_WORKFLOW_REF": releases.REPO + "/.github/workflows/prewatch-ledger-read-diagnostic.yml@refs/heads/main",
        "GITHUB_EVENT_NAME": "workflow_dispatch",
        "GITHUB_JOB": "isolated-write",
        "GITHUB_ACTOR": "Maremoo2",
        "GITHUB_ACTOR_ID": "157383570",
        "GITHUB_RUN_ATTEMPT": "1",
        "COLLECTOR_TEST_APPROVAL": APPROVAL,
    }
    require(all(env.get(k) == v for k, v in expected.items()), "POSITIVE_TEST_CONTEXT_INVALID")
    require(env.get("OPERATOR_MODE") in {"isolated_write_check", "isolated_write"}, "POSITIVE_TEST_MODE_INVALID")
    raw = env.get("OPERATOR_APPROVAL_B64", "")
    require(bool(raw) and len(raw.encode()) <= 48 * 1024, "POSITIVE_TEST_APPROVAL_MISSING")
    try:
        compressed = base64.b64decode(raw, validate=True)
        inflater = zlib.decompressobj()
        payload = inflater.decompress(compressed, 160_001)
        require(inflater.eof and not inflater.unused_data and len(payload) <= 160_000,
                "POSITIVE_TEST_APPROVAL_INVALID")
        a = json.loads(payload)
    except (ValueError, zlib.error):
        raise ValueError("POSITIVE_TEST_APPROVAL_INVALID") from None
    require(isinstance(a, dict) and set(a) == {
        "operator_run_number", "collector_run_id", "mode", "race_id", "packet_sha256",
        "envelope_sha256", "packet", "envelope",
    }, "POSITIVE_TEST_APPROVAL_INVALID")
    require(a["operator_run_number"] == env["GITHUB_RUN_NUMBER"] and a["mode"] == env["OPERATOR_MODE"]
            and a["collector_run_id"] == env["COLLECTOR_RUN_ID"]
            and a["collector_run_id"].isdecimal(), "POSITIVE_TEST_APPROVAL_SCOPE_CONFLICT")
    packet, envelope = a["packet"], a["envelope"]
    require(isinstance(packet, dict) and isinstance(envelope, dict), "POSITIVE_TEST_APPROVAL_INVALID")
    require(packet.get("replay_only") is False, "REPLAY_PACKET")
    require(digest(packet) == a["packet_sha256"] and digest(envelope) == a["envelope_sha256"]
            and packet["selected"]["metadata"]["ledger_race_id"] == a["race_id"],
            "POSITIVE_TEST_EVIDENCE_CONFLICT")
    return a


class OneBatchWorkbook:
    def __init__(self, sheet):
        self.sheet = sheet
        self.id = sheet.id
        self.calls = 0

    def fetch_sheet_metadata(self, **kwargs):
        return self.sheet.fetch_sheet_metadata(**kwargs)

    def values_get(self, *args, **kwargs):
        return self.sheet.values_get(*args, **kwargs)

    def batch_update(self, body):
        require(self.calls == 0, "POSITIVE_TEST_DUPLICATE_BATCH")
        self.calls += 1
        return self.sheet.batch_update(body)


def verify_selected(feed, index, ids, packet, reference):
    require(packet["collector_run_id"] == index["run_id"] and packet["date_oslo"] == index["date_oslo"]
            and packet["index_sha256"] == source_digest((feed / "index.json").read_bytes()),
            "POSITIVE_TEST_SOURCE_INDEX_CONFLICT")
    selected = packet["selected"]
    race = selected["source_pack"]["program"]["race"]
    candidates = [
        q for q in index["race_queue"]
        if q["meeting_id"] == race["meeting_id"] and q["race_number"] == race["race_number"]
    ]
    require(len(candidates) == 1, "POSITIVE_TEST_SOURCE_RACE_CONFLICT")
    metadata, pack = validate_race(feed, index, candidates[0], reference, ids, 0)
    require(selected == {"metadata": metadata, "source_pack": transport_projection(pack)},
            "POSITIVE_TEST_SOURCE_PACKET_CONFLICT")
    return race


def require_protected_environment(read):
    base = f"repos/{releases.REPO}/environments/prewatch-isolated-test"
    env = json.loads(read(base))
    rules = json.loads(read(f"{base}/deployment-branch-policies?per_page=100"))
    policy = env.get("deployment_branch_policy") or {}
    require(policy.get("custom_branch_policies") is True and policy.get("protected_branches") is False
            and rules.get("total_count") == 1
            and [(x.get("name"), x.get("type")) for x in rules.get("branch_policies", [])] == [("main", "branch")],
            "POSITIVE_TEST_ENVIRONMENT_NOT_PROTECTED")


def run(env, clock=lambda: datetime.now(UTC)):
    from hbi import phase_a_test_runtime as runtime
    from hbi.phase_a_contract import validate_envelope
    from hbi.phase_a_finalizer import TestRechecks

    writer = runtime.writer
    a = approved_input(env, writer.digest)
    require_protected_environment(runtime.gh_bytes)
    packet, envelope = a["packet"], a["envelope"]
    readonly = a["mode"] == "isolated_write_check"
    sha = a["packet_sha256"]
    adapted = runtime.adapt_ready_packet(packet, expected_packet_sha256=sha)
    validate_envelope(envelope, adapted)
    require(len(adapted["runners"]) + 4 <= 13, "ISOLATED_ROW_CAP_EXCEEDED")
    target = runtime.target_id(env)
    viewer = env.get("PREWATCH_LEDGER_ACCESS_TOKEN", "")
    token = env.get("PREWATCH_TEST_ACCESS_TOKEN", "")
    require(bool(viewer and token) and viewer != token
            and bool(env.get("PREWATCH_LEDGER_SPREADSHEET_ID"))
            and env["PREWATCH_LEDGER_SPREADSHEET_ID"] != target, "POSITIVE_TEST_IDENTITY_CONFLICT")

    with tempfile.TemporaryDirectory() as folder:
        feed, archive, notes, artifact_id, artifact_hash = runtime.verified_bridge(
            a["collector_run_id"], Path(folder), source_sha=env["GITHUB_SHA"],
        )
        index = json.loads((feed / "index.json").read_bytes())
        receipt = releases.readback(index, a["collector_run_id"], env["GITHUB_RUN_ID"], clock=clock)
        now = clock()
        require(0 <= (now - releases.stamp(receipt["read_finished_utc"])).total_seconds()
                <= releases.MAX_RECEIPT_AGE, "RELEASE_RECEIPT_STALE")
        ids = verify_sources(feed, archive, notes, receipt["records"], now, verified_receipt=True)
        race = verify_selected(feed, index, ids, packet, adapted["reference"])
        prefix = f"{index['date_oslo']}/{index['run_id']}/meetings/{race['meeting_id']}/"
        with zipfile.ZipFile(archive) as bundle:
            starts = bundle.read(prefix + "starts.raw.json")
            detail = bundle.read(prefix + f"race_{race['race_number']:02d}.raw.json")

        def read_rechecks(expected_sha):
            require(expected_sha == sha, "POSITIVE_TEST_EVIDENCE_CONFLICT")
            archive_at = current_archive(index, clock=clock)
            roster_at = recheck_roster(packet, archive, clock=clock)
            ledger = final_ledger(packet, clock=clock)
            at = final_gate(packet, roster_at, archive_at, ledger, clock=clock)
            check_live_packet({**packet, "release_receipt": {
                "read_finished_utc": receipt["read_finished_utc"],
            }}, at)
            return TestRechecks(sha, index["run_id"], adapted["roster_sha256"], roster_at,
                                archive_at, writer.stamp(ledger["read_finished_utc"]),
                                frozenset(ledger["completed_ids"]))

        args = dict(expected_sha=sha, read_rechecks=read_rechecks, race_bytes=detail, starts_bytes=starts)
        if readonly:
            book = runtime.open_test_workbook(env)
            before = runtime.snapshot(book)
            writer.prepare_live(packet, envelope, **args)
            require(before == runtime.snapshot(book) and book.write_attempts == 0,
                    "POSITIVE_TEST_PREFLIGHT_LEDGER_CHANGED")
            answer = {"status": "POSITIVE_TEST_OPERATOR_CHECK_PASS", "write_attempts": 0}
        else:
            import gspread
            from google.oauth2.credentials import Credentials

            book = OneBatchWorkbook(gspread.authorize(
                Credentials(token=token, scopes=[SCOPE])).open_by_key(target))
            answer = writer.submit_approved_isolated_test(
                book, packet, envelope, approval=APPROVAL, race_id=a["race_id"],
                expected_envelope_sha=a["envelope_sha256"], **args,
            )
            answer["write_attempts"] = book.calls
        return {**answer, "collector_artifact_id": artifact_id, "collector_artifact_sha256": artifact_hash,
                "race_id": a["race_id"], "packet_sha256": sha, "envelope_sha256": a["envelope_sha256"]}


if __name__ == "__main__":
    try:
        result = run(os.environ)
        print(json.dumps(result))
        require(result["status"] in {"POSITIVE_TEST_OPERATOR_CHECK_PASS", "WRITE_CONFIRMED",
                                     "ALREADY_WRITTEN_VERIFIED"}, "POSITIVE_TEST_FAILED")
    except Exception as exc:
        reason = str(exc)
        print(reason if re.fullmatch(r"[A-Z][A-Z0-9_]{2,100}", reason) else "POSITIVE_TEST_FAILED_CLOSED")
        raise SystemExit(1) from None
