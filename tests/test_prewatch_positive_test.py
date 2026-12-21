import base64
import json
import zlib
from types import SimpleNamespace

import pytest

from collector import prewatch_positive_test as operator


def encode(bound):
    return base64.b64encode(zlib.compress(json.dumps(bound).encode())).decode()


def approval():
    packet = {"replay_only": False, "selected": {"metadata": {"ledger_race_id": "race"}}}
    envelope = {"draft": "frozen"}
    digest = lambda v: json.dumps(v, sort_keys=True)
    bound = {
        "operator_run_number": "123", "collector_run_id": "456", "mode": "isolated_write",
        "race_id": "race", "packet_sha256": digest(packet), "envelope_sha256": digest(envelope),
        "packet": packet, "envelope": envelope,
    }
    env = {
        "GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": operator.releases.REPO,
        "GITHUB_REPOSITORY_ID": str(operator.releases.REPO_ID), "GITHUB_REF": "refs/heads/main",
        "GITHUB_WORKFLOW_REF": operator.releases.REPO + "/.github/workflows/prewatch-ledger-read-diagnostic.yml@refs/heads/main",
        "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_JOB": "isolated-write",
        "GITHUB_ACTOR": "Maremoo2", "GITHUB_ACTOR_ID": "157383570", "GITHUB_RUN_ATTEMPT": "1",
        "COLLECTOR_TEST_APPROVAL": operator.APPROVAL, "OPERATOR_MODE": "isolated_write",
        "GITHUB_RUN_NUMBER": "123", "COLLECTOR_RUN_ID": "456", "OPERATOR_APPROVAL_B64": encode(bound),
    }
    return env, bound, digest


@pytest.mark.parametrize(("field", "reason"), [
    ("GITHUB_REF", "POSITIVE_TEST_CONTEXT_INVALID"),
    ("GITHUB_ACTOR_ID", "POSITIVE_TEST_CONTEXT_INVALID"),
    ("GITHUB_RUN_ATTEMPT", "POSITIVE_TEST_CONTEXT_INVALID"),
    ("COLLECTOR_TEST_APPROVAL", "POSITIVE_TEST_CONTEXT_INVALID"),
    ("GITHUB_RUN_NUMBER", "POSITIVE_TEST_APPROVAL_SCOPE_CONFLICT"),
    ("COLLECTOR_RUN_ID", "POSITIVE_TEST_APPROVAL_SCOPE_CONFLICT"),
    ("OPERATOR_APPROVAL_B64", "POSITIVE_TEST_APPROVAL_MISSING"),
])
def test_protected_one_run_approval(field, reason):
    env, bound, digest = approval()
    assert operator.approved_input(env, digest) == bound
    env[field] = ""
    with pytest.raises(ValueError, match=reason):
        operator.approved_input(env, digest)


@pytest.mark.parametrize("field", ["packet_sha256", "envelope_sha256", "race_id"])
def test_approval_refuses_changed_evidence(field):
    env, bound, digest = approval()
    bound[field] = "different"
    env["OPERATOR_APPROVAL_B64"] = encode(bound)
    with pytest.raises(ValueError, match="POSITIVE_TEST_EVIDENCE_CONFLICT"):
        operator.approved_input(env, digest)


def test_replay_refused_even_if_approved():
    env, bound, digest = approval()
    bound["packet"]["replay_only"] = True
    bound["packet_sha256"] = digest(bound["packet"])
    env["OPERATOR_APPROVAL_B64"] = encode(bound)
    with pytest.raises(ValueError, match="REPLAY_PACKET"):
        operator.approved_input(env, digest)


@pytest.mark.parametrize("branch", ["main", "*", "feature"])
def test_environment_requires_exact_main(branch):
    def get(endpoint):
        if "deployment-branch-policies" in endpoint:
            body = {"total_count": 1, "branch_policies": [{"name": branch, "type": "branch"}]}
        else:
            body = {"deployment_branch_policy": {"custom_branch_policies": True, "protected_branches": False}}
        return json.dumps(body)

    if branch == "main":
        operator.require_protected_environment(get)
    else:
        with pytest.raises(ValueError, match="POSITIVE_TEST_ENVIRONMENT_NOT_PROTECTED"):
            operator.require_protected_environment(get)


def test_one_batch_even_after_ambiguous_response():
    calls = []

    def submit(body):
        calls.append(body)
        raise TimeoutError

    workbook = operator.OneBatchWorkbook(SimpleNamespace(id="test", batch_update=submit))
    with pytest.raises(TimeoutError):
        workbook.batch_update({"requests": []})
    with pytest.raises(ValueError, match="POSITIVE_TEST_DUPLICATE_BATCH"):
        workbook.batch_update({"requests": []})
    assert workbook.calls == len(calls) == 1

def test_oversized_or_noncompressed_approval_is_rejected():
    env, bound, digest = approval()
    env["OPERATOR_APPROVAL_B64"] = encode({**bound, "padding": "x" * 160_001})
    with pytest.raises(ValueError, match="POSITIVE_TEST_APPROVAL_INVALID"):
        operator.approved_input(env, digest)
    env["OPERATOR_APPROVAL_B64"] = json.dumps(bound)
    with pytest.raises(ValueError, match="POSITIVE_TEST_APPROVAL_INVALID"):
        operator.approved_input(env, digest)


def test_pinned_bridge_rejects_incorrect_collector_sha(monkeypatch, tmp_path):
    runtime = pytest.importorskip("hbi.phase_a_test_runtime")

    source_sha = "a" * 40
    run = {
        "id": 456, "head_sha": "b" * 40,
        "repository": {"id": runtime.SOURCE_ID},
        "head_repository": {"id": runtime.SOURCE_ID},
    }
    monkeypatch.setattr(runtime, "gh_bytes", lambda _: json.dumps(run).encode())
    with pytest.raises(ValueError, match="COLLECTOR_RUN_NOT_APPROVED"):
        runtime.verified_bridge("456", tmp_path, source_sha=source_sha)
