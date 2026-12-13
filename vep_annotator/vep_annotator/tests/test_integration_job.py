"""Tests of the Job DSL of the gain-vep-integration Jenkins job."""
import re
from pathlib import Path

# vep_annotator/vep_annotator/tests/ -> vep_annotator/jenkins-jobs/
INTEGRATION_JOB_DSL = (
    Path(__file__).resolve().parents[2] / "jenkins-jobs" / "integration.groovy"
)


def test_integration_job_has_no_cron_trigger() -> None:
    """The Job DSL declares no timer trigger in any Job DSL form."""
    # gain-nightly runs the job each night with UPSTREAM_BUILD pinned to
    # its master rebuild (gain#2412). A cron run has no pin, and so it
    # can copy the wheel of a docs-only master build (gain#2649).
    text = INTEGRATION_JOB_DSL.read_text(encoding="utf-8")

    assert "cron(" not in text
    # `triggers { cron { spec(...) } }` and `parameterizedCron(...)` have
    # no `cron(` substring.
    assert "cron" not in text.lower()
    assert re.search(r"\btriggers\s*\{", text) is None
