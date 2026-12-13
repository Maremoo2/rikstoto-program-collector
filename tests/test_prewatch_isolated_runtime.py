import pytest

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
