from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from collector import prewatch_isolated_runtime as runtime
from collector import prewatch_shadow_mailbox as mailbox
from collector.prewatch_isolated_runtime import require_context

CONTEXT = {
    "GITHUB_ACTIONS": "true",
    "GITHUB_REPOSITORY": "Maremoo2/rikstoto-program-collector",
    "GITHUB_REPOSITORY_ID": "1424144324",
    "GITHUB_REF": "refs/heads/main",
    "GITHUB_WORKFLOW_REF": "Maremoo2/rikstoto-program-collector/.github/workflows/prewatch-ledger-read-diagnostic.yml@refs/heads/main",
    "GITHUB_EVENT_NAME": "workflow_dispatch",
    "GITHUB_JOB": "isolated-test",
    "GITHUB_ACTOR": "Maremoo2",
    "GITHUB_ACTOR_ID": "157383570",
    "COLLECTOR_TEST_APPROVAL": "COLLECTOR_TEST_PREFLIGHT_ONLY",
}


def test_exact_isolated_context():
    require_context(CONTEXT)


@pytest.mark.parametrize("field", CONTEXT)
def test_isolated_context_rejects_missing_or_changed_claim(field):
    with pytest.raises(ValueError, match="COLLECTOR_TEST_CONTEXT_INVALID"):
        require_context({**CONTEXT, field: "invalid"})

@pytest.mark.parametrize("roster_seconds", [2, 31])
def test_slow_archive_scan_precedes_roster_without_relaxing_expiry(monkeypatch, roster_seconds):
    now = datetime(2026, 12, 13, 18, 20, tzinfo=timezone.utc)
    cutoff = now + timedelta(minutes=3)
    order = []

    def clock():
        return now

    def check(kind, seconds):
        nonlocal now
        order.append(kind)
        now += timedelta(seconds=seconds)
        return now

    monkeypatch.setattr(runtime, "current_archive", lambda *a, **k: check("archive", 45))
    monkeypatch.setattr(runtime, "recheck_roster", lambda *a, **k: check("roster", roster_seconds))
    monkeypatch.setattr(runtime, "final_ledger", lambda *a, **k: {
        "read_finished_utc": check("ledger", 1).isoformat(),
    })
    monkeypatch.setattr(mailbox, "check_live_packet", lambda *args: None)

    def require(ok, reason):
        if not ok:
            raise ValueError(reason)

    betting = SimpleNamespace(
        writer=SimpleNamespace(digest=lambda packet: "digest"),
        adapt_ready_packet=lambda *a, **k: {
            "deadline": cutoff, "start": cutoff + timedelta(minutes=4),
        },
        require=require,
    )
    if roster_seconds > mailbox.MAX_FINAL_AGE:
        with pytest.raises(ValueError, match="SHADOW_FINAL_RECHECK_EXPIRED"):
            runtime.recheck_sources(betting, {}, None, {}, clock=clock)
    else:
        assert runtime.recheck_sources(betting, {}, None, {}, clock=clock) == {
            "archive_recheck_age_seconds": 3,
            "roster_recheck_age_seconds": 1,
            "ledger_recheck_age_seconds": 0,
        }
    assert order == ["archive", "roster", "ledger"]
