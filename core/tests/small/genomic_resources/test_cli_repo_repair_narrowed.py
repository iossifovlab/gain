# pylint: disable=C0116,W0621
"""``repo-repair`` in a git work tree checks only what git reports changed.

Each test builds a GRR in a temporary ``git init`` repository and reads
the ``repair mode:`` line that the run logs. The repository does not
ignore ``.grr``, so the tests also show that a change inside a ``.grr/``
directory is not a change.
"""
import gzip
import json
import logging
import os
import pathlib
import re
import shutil
import sqlite3
import subprocess

import pytest
from gain.genomic_resources import cli_manifest
from gain.genomic_resources.cli import cli_manage
from gain.genomic_resources.cli_repair import RepairBaseline, write_baseline
from gain.genomic_resources.fsspec_protocol import FsspecReadWriteProtocol
from gain.genomic_resources.testing.annotation_pipeline_builder import (
    an_annotation_pipeline,
)
from gain.genomic_resources.testing.bigwig_score_builder import a_bigwig_score
from gain.genomic_resources.testing.builders import a_basic_resource, a_grr
from gain.genomic_resources.testing.reference_genome_builder import (
    a_reference_genome,
)
from gain.genomic_resources.testing.table_score_builder import (
    PositionScoreBuilder,
    a_position_score,
)
from gain.templates.static_assets import (
    ROBOTO_FONT_PATH,
    SQLITE_WASM_MODULE_PATH,
)

from .conftest import dvc_sidecar

GIT = shutil.which("git")

pytestmark = pytest.mark.skipif(GIT is None, reason="git is not on PATH")

_MODE_LINE = re.compile(
    r"repair mode: (?:"
    r"narrowed against (?P<sha>[0-9a-f]+), "
    r"picked (?P<picked>\d+)(?: of (?P<total>\d+))? resources"
    r"|full \((?P<reason>[^)]*)\))")

_RESOURCE_COUNT = 5


def git(repo: pathlib.Path, *args: str) -> str:
    """Run git in the repo with a fixed identity and no global config."""
    env = {
        **os.environ,
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
    }
    result = subprocess.run(
        [GIT or "git", "-c", "user.name=Test",
         "-c", "user.email=test@example.com", "-C", str(repo), *args],
        env=env, check=True, capture_output=True, text=True)
    return result.stdout


def commit_all(repo: pathlib.Path, message: str = "commit") -> None:
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "--allow-empty", "-m", message)


def _a_score(genome_id: str) -> PositionScoreBuilder:
    return (
        a_position_score().with_score("s", "float")
        .with_data("chrom pos_begin s\nchr1 1 0.5\nchr1 2 0.25\n")
        .with_labels(reference_genome=genome_id))


def build_grr(root: pathlib.Path) -> pathlib.Path:
    """Build two genomes, a score for each and a basic resource."""
    (
        a_grr()
        .with_resource(
            "g1", a_reference_genome().with_chromosome("chr1", "A" * 100))
        .with_resource(
            "g2", a_reference_genome().with_chromosome("chr1", "C" * 100))
        .with_resource("s1", _a_score("g1"))
        .with_resource("s2", _a_score("g2"))
        .with_resource("basic", a_basic_resource())
        .build_repo(root)
    )
    return root


@pytest.fixture
def grr_dir(tmp_path: pathlib.Path) -> pathlib.Path:
    """A fixture GRR in a git work tree with one commit."""
    root = build_grr(tmp_path / "grr")
    git(root, "init", "-q")
    commit_all(root, "fixture")
    return root


def repair(
    root: pathlib.Path, caplog: pytest.LogCaptureFixture, *args: str,
) -> re.Match[str]:
    """Run ``repo-repair`` and return the match of its mode line."""
    caplog.clear()
    with caplog.at_level(logging.INFO), \
            caplog.at_level(logging.DEBUG, logger="grr_manage"):
        cli_manage(["repo-repair", "-R", str(root), "-j", "1", *args])
    return mode_of(caplog)


def mode_of(caplog: pytest.LogCaptureFixture) -> re.Match[str]:
    matches = [
        match for record in caplog.records
        if (match := _MODE_LINE.search(record.getMessage())) is not None]
    assert len(matches) == 1, caplog.text
    return matches[0]


def picked_ids(caplog: pytest.LogCaptureFixture) -> list[str]:
    """Return the ids that the debug line of a narrowed repair names."""
    prefix = "picked resources: "
    lines = [
        message for record in caplog.records
        if (message := record.getMessage()).startswith(prefix)]
    assert len(lines) == 1, caplog.text
    names = lines[0].removeprefix(prefix)
    return names.split(", ") if names else []


def picked(mode: re.Match[str]) -> int:
    assert mode["picked"] is not None, mode.group(0)
    return int(mode["picked"])


def baseline_file(root: pathlib.Path) -> pathlib.Path:
    return root / ".grr" / "repair_baseline.json"


def test_the_first_run_is_full_and_writes_the_baseline(
    grr_dir: pathlib.Path, caplog: pytest.LogCaptureFixture,
) -> None:
    mode = repair(grr_dir, caplog)

    assert mode["reason"] == "no repair baseline"
    assert baseline_file(grr_dir).exists()


def test_a_run_picks_the_resources_whose_output_was_committed(
    grr_dir: pathlib.Path, caplog: pytest.LogCaptureFixture,
) -> None:
    repair(grr_dir, caplog)
    commit_all(grr_dir, "output of the first run")

    second = repair(grr_dir, caplog)
    third = repair(grr_dir, caplog)

    # The first run built the statistics and the pages of every resource.
    assert picked(second) == _RESOURCE_COUNT
    assert second["total"] in (None, str(_RESOURCE_COUNT))
    assert picked(third) == 0


@pytest.fixture
def repaired_grr(
    grr_dir: pathlib.Path, caplog: pytest.LogCaptureFixture,
) -> pathlib.Path:
    """The fixture GRR repaired twice, with the output committed: the
    next run picks no resource."""
    repair(grr_dir, caplog)
    commit_all(grr_dir, "output of the first run")
    repair(grr_dir, caplog)
    commit_all(grr_dir, "output of the second run")
    return grr_dir


def test_an_uncommitted_edit_of_a_config_picks_only_its_resource(
    repaired_grr: pathlib.Path, caplog: pytest.LogCaptureFixture,
) -> None:
    config = repaired_grr / "basic" / "genomic_resource.yaml"
    config.write_text(
        config.read_text() + "meta:\n  summary: edited\n")

    first = repair(repaired_grr, caplog)
    first_ids = picked_ids(caplog)
    commit_all(repaired_grr, "edit and its output")
    second = repair(repaired_grr, caplog)
    second_ids = picked_ids(caplog)
    commit_all(repaired_grr, "output of the second run")
    third = repair(repaired_grr, caplog)

    assert picked(first) == 1
    assert first_ids == ["basic"]
    assert picked(second) == 1
    assert second_ids == ["basic"]
    assert picked(third) == 0


def test_a_genome_change_picks_the_scores_that_name_it(
    repaired_grr: pathlib.Path, caplog: pytest.LogCaptureFixture,
) -> None:
    config = repaired_grr / "g1" / "genomic_resource.yaml"
    config.write_text(
        config.read_text() + "meta:\n  summary: edited genome\n")

    mode = repair(repaired_grr, caplog)

    assert picked(mode) == 2
    assert picked_ids(caplog) == ["g1", "s1"]


def test_a_baseline_commit_that_is_not_an_ancestor_gives_a_full_run(
    repaired_grr: pathlib.Path, caplog: pytest.LogCaptureFixture,
) -> None:
    # The baseline names the commit before the last one. A soft reset
    # keeps the work tree, the baseline file too.
    git(repaired_grr, "reset", "-q", "--soft", "HEAD~2")

    mode = repair(repaired_grr, caplog)
    baseline = json.loads(baseline_file(repaired_grr).read_text())

    assert mode["reason"] == "the baseline commit is not an ancestor of HEAD"
    assert baseline["commit"] == git(
        repaired_grr, "rev-parse", "HEAD").strip()


@pytest.mark.parametrize(("field", "reason"), [
    ("gain_version", "the gain version differs from the baseline"),
    ("templates_digest", "the templates digest differs from the baseline"),
])
def test_a_baseline_of_other_code_gives_a_full_run(
    repaired_grr: pathlib.Path, caplog: pytest.LogCaptureFixture,
    field: str, reason: str,
) -> None:
    baseline = json.loads(baseline_file(repaired_grr).read_text())
    baseline[field] = "other"
    baseline_file(repaired_grr).write_text(json.dumps(baseline))

    mode = repair(repaired_grr, caplog)
    next_mode = repair(repaired_grr, caplog)

    assert mode["reason"] == reason
    # The full run replaced the stale baseline.
    assert picked(next_mode) == 0


@pytest.mark.parametrize("option", ["--full", "--force", "--without-dvc"])
def test_an_option_gives_a_full_run_of_an_unchanged_grr(
    repaired_grr: pathlib.Path, caplog: pytest.LogCaptureFixture,
    option: str,
) -> None:
    baseline = json.loads(baseline_file(repaired_grr).read_text())
    baseline["gain_version"] = "other"
    baseline_file(repaired_grr).write_text(json.dumps(baseline))

    mode = repair(repaired_grr, caplog, option)
    rewritten = json.loads(baseline_file(repaired_grr).read_text())

    assert mode["reason"] == option
    assert rewritten["gain_version"] != "other"


def test_a_dry_run_writes_no_baseline(
    repaired_grr: pathlib.Path, caplog: pytest.LogCaptureFixture,
) -> None:
    baseline_file(repaired_grr).unlink()

    mode = repair(repaired_grr, caplog, "--dry-run")

    assert mode["reason"] == "no repair baseline"
    assert not baseline_file(repaired_grr).exists()


def test_a_run_with_failures_writes_no_baseline(
    repaired_grr: pathlib.Path, caplog: pytest.LogCaptureFixture,
) -> None:
    baseline_file(repaired_grr).unlink()
    (repaired_grr / "s2" / "genomic_resource.yaml").write_text(
        "type: position_score\ntable:\n  filename: missing.txt\n")

    with pytest.raises(SystemExit) as exit_status:
        repair(repaired_grr, caplog)

    assert exit_status.value.code == 1
    assert "failed resources" in caplog.text
    assert not baseline_file(repaired_grr).exists()


def test_an_edit_of_a_root_file_picks_no_resource(
    repaired_grr: pathlib.Path, caplog: pytest.LogCaptureFixture,
) -> None:
    notes = repaired_grr / "notes.txt"
    notes.write_text("first\n")
    commit_all(repaired_grr, "notes")
    repair(repaired_grr, caplog)
    notes.write_text("second\n")

    mode = repair(repaired_grr, caplog)

    assert picked(mode) == 0


def test_outside_a_git_work_tree_the_run_is_full_and_writes_no_baseline(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture,
) -> None:
    root = build_grr(tmp_path / "plain")

    mode = repair(root, caplog)

    assert mode["reason"] == "the GRR is not in a git work tree"
    assert not baseline_file(root).exists()


def test_repo_repair_help_lists_full(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as exit_status:
        cli_manage(["repo-repair", "--help"])

    assert exit_status.value.code == 0
    assert "--full" in capsys.readouterr().out


def test_resource_repair_refuses_full() -> None:
    with pytest.raises(SystemExit) as exit_status:
        cli_manage(["resource-repair", "--full"])

    assert exit_status.value.code == 2


def test_a_change_inside_a_grr_directory_picks_no_resource(
    repaired_grr: pathlib.Path, caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tracked = repaired_grr / git(repaired_grr, "ls-files", "s1/.grr").split()[0]
    tracked.write_text(tracked.read_text() + "# edited\n")
    (repaired_grr / "basic" / ".grr" / "new.state").write_text("new\n")
    calls: list[str] = []
    count_calls(
        monkeypatch, FsspecReadWriteProtocol, "get_all_resources", calls)

    mode = repair(repaired_grr, caplog)

    assert picked(mode) == 0
    assert mode["total"] is None
    assert not calls, calls


def test_a_narrowed_run_leaves_an_unpicked_resource_alone(
    repaired_grr: pathlib.Path, caplog: pytest.LogCaptureFixture,
) -> None:
    # Hide the deletion of a page from git: only a full run sees it.
    page = repaired_grr / "s2" / "index.html"
    git(repaired_grr, "update-index", "--skip-worktree", "s2/index.html")
    page.unlink()

    narrowed = repair(repaired_grr, caplog)
    page_after_narrowed = page.exists()
    full = repair(repaired_grr, caplog, "--full")

    assert picked(narrowed) == 0
    assert not page_after_narrowed
    assert full["reason"] == "--full"
    assert page.exists()


def test_a_grr_that_git_ignores_gets_a_full_run(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture,
) -> None:
    project = tmp_path / "project"
    root = build_grr(project / "data" / "grr")
    git(project, "init", "-q")
    (project / ".gitignore").write_text("data/\n")
    commit_all(project, "project")
    repair(root, caplog)
    config = root / "s1" / "genomic_resource.yaml"
    config.write_text(config.read_text() + "meta:\n  summary: edited\n")

    mode = repair(root, caplog)

    assert mode["reason"] == "git ignores the GRR"
    assert not baseline_file(root).exists()


def test_a_baseline_commit_that_is_not_a_sha_gives_a_full_run(
    repaired_grr: pathlib.Path, caplog: pytest.LogCaptureFixture,
) -> None:
    baseline = json.loads(baseline_file(repaired_grr).read_text())
    baseline["commit"] = "--output=elsewhere"
    baseline_file(repaired_grr).write_text(json.dumps(baseline))

    mode = repair(repaired_grr, caplog)

    assert mode["reason"] == "the repair baseline cannot be read"


def test_a_baseline_whose_unbuilt_is_not_a_list_gives_a_full_run(
    repaired_grr: pathlib.Path, caplog: pytest.LogCaptureFixture,
) -> None:
    baseline = json.loads(baseline_file(repaired_grr).read_text())
    baseline["unbuilt"] = "abc"
    baseline_file(repaired_grr).write_text(json.dumps(baseline))

    mode = repair(repaired_grr, caplog)

    assert mode["reason"] == "the repair baseline cannot be read"


def test_an_edit_of_a_gitignore_above_the_grr_picks_every_resource(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture,
) -> None:
    project = tmp_path / "project"
    root = build_grr(project / "grr")
    git(project, "init", "-q")
    commit_all(project, "fixture")
    repair(root, caplog)
    commit_all(project, "output of the first run")
    repair(root, caplog)
    commit_all(project, "output of the second run")
    (project / ".gitignore").write_text("*.bak\n")

    mode = repair(root, caplog)

    assert picked(mode) == _RESOURCE_COUNT


def unbuilt_of(root: pathlib.Path) -> list[str]:
    unbuilt = json.loads(baseline_file(root).read_text())["unbuilt"]
    assert isinstance(unbuilt, list)
    return [str(item) for item in unbuilt]


def test_an_unbuilt_score_stays_in_the_baseline_until_its_payload_is_here(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture,
) -> None:
    root = tmp_path / "grr"
    (
        a_grr()
        .with_resource(
            "genome",
            a_reference_genome().with_chromosome("chr1", "A" * 1000))
        .with_resource(
            "score", a_bigwig_score().with_labels(reference_genome="genome"))
        .build_repo(root)
    )
    payload = root / "score" / "data.bw"
    payload.with_suffix(".bw.dvc").write_text(
        dvc_sidecar(payload.name, payload.read_bytes()))
    git(root, "init", "-q")
    # DVC keeps the payload out of git.
    (root / ".git" / "info" / "exclude").write_text("/score/data.bw\n")
    commit_all(root, "fixture")
    repair(root, caplog)
    # A GRR from before the chromosome lengths were stored: the derived
    # files of the score are stale.
    (root / "score" / "statistics" / "chrom_lengths.json").unlink()
    commit_all(root, "output of the first run")
    stash = tmp_path / "data.bw"
    payload.rename(stash)

    # Picked for its committed output, and left unbuilt: no payload.
    without_payload = repair(root, caplog)
    unbuilt_first = unbuilt_of(root)
    commit_all(root, "output of the second run")
    # Picked as unbuilt, and still unbuilt.
    still_without_payload = repair(root, caplog)
    unbuilt_second = unbuilt_of(root)
    stash.rename(payload)
    # Picked as unbuilt, with no change in git, and built.
    with_payload = repair(root, caplog)

    assert picked(without_payload) == 2
    assert unbuilt_first == ["score"]
    assert picked(still_without_payload) == 1
    assert unbuilt_second == ["score"]
    assert picked(with_payload) == 1
    assert picked_ids(caplog) == ["score"]
    assert (root / "score" / "statistics" / "chrom_lengths.json").exists()
    assert unbuilt_of(root) == []


def test_a_git_error_gives_a_full_run_with_a_warning(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = build_grr(tmp_path / "grr")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake_git = bin_dir / "git"
    fake_git.write_text(
        "#!/bin/sh\necho 'fatal: detected dubious ownership' >&2\nexit 128\n")
    fake_git.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")

    mode = repair(root, caplog)

    assert mode["reason"] == "git cannot read the work tree"
    assert any(
        record.levelno == logging.WARNING
        and "dubious ownership" in record.getMessage()
        for record in caplog.records)
    assert not baseline_file(root).exists()


def test_the_locale_does_not_change_the_reason_outside_a_work_tree(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = build_grr(tmp_path / "plain")
    monkeypatch.setenv("LANG", "de_DE.UTF-8")
    monkeypatch.setenv("LANGUAGE", "de")

    mode = repair(root, caplog)

    assert mode["reason"] == "the GRR is not in a git work tree"


def test_the_baseline_write_does_not_follow_a_symlink(
    tmp_path: pathlib.Path,
) -> None:
    root = tmp_path / "grr"
    (root / ".grr").mkdir(parents=True)
    outside = tmp_path / "outside.txt"
    outside.write_text("outside\n")
    (root / ".grr" / "repair_baseline.json.tmp").symlink_to(outside)

    write_baseline(root, RepairBaseline("0" * 40, "v", "d"))

    assert outside.read_text() == "outside\n"
    assert json.loads(baseline_file(root).read_text())["commit"] == "0" * 40


def test_an_edit_of_the_root_gitignore_picks_every_resource(
    repaired_grr: pathlib.Path, caplog: pytest.LogCaptureFixture,
) -> None:
    (repaired_grr / "basic" / "x.bak").write_text("backup\n")
    repair(repaired_grr, caplog)
    commit_all(repaired_grr, "a backup file and its manifest")
    repair(repaired_grr, caplog)
    commit_all(repaired_grr, "output of the run")
    (repaired_grr / ".gitignore").write_text("*.bak\n")

    mode = repair(repaired_grr, caplog)

    assert picked(mode) == _RESOURCE_COUNT
    assert "x.bak" not in (repaired_grr / "basic" / ".MANIFEST").read_text()


def test_a_deleted_genome_picks_the_scores_that_name_it(
    repaired_grr: pathlib.Path, caplog: pytest.LogCaptureFixture,
) -> None:
    git(repaired_grr, "rm", "-q", "-r", "g1")
    commit_all(repaired_grr, "delete g1")

    mode = mode_of_any_exit(repaired_grr, caplog)

    assert picked(mode) == 1
    assert picked_ids(caplog) == ["s1"]


def mode_of_any_exit(
    root: pathlib.Path, caplog: pytest.LogCaptureFixture,
) -> re.Match[str]:
    """Return the mode line of a run that may end with failures."""
    try:
        return repair(root, caplog)
    except SystemExit:
        return mode_of(caplog)


def test_a_discarded_output_of_a_run_picks_its_resource_again(
    repaired_grr: pathlib.Path, caplog: pytest.LogCaptureFixture,
) -> None:
    # A GRR that keeps the baseline out of git: a checkout of the work
    # tree does not restore an older baseline.
    git(repaired_grr, "rm", "-q", "--cached", ".grr/repair_baseline.json")
    (repaired_grr / ".git" / "info" / "exclude").write_text(
        "/.grr/repair_baseline.json\n")
    config = repaired_grr / "s1" / "genomic_resource.yaml"
    config.write_text(
        config.read_text() + "meta:\n  summary: edited score\n")
    commit_all(repaired_grr, "edit s1")
    repair(repaired_grr, caplog)
    # The operator throws away the uncommitted output of the run.
    git(repaired_grr, "checkout", "--", ".")

    mode = repair(repaired_grr, caplog)

    assert picked(mode) == 1
    assert picked_ids(caplog) == ["s1"]


def settled_grr(root: pathlib.Path, caplog: pytest.LogCaptureFixture) -> None:
    """Put the GRR at ``root`` in git and repair it until a run picks 0."""
    git(root, "init", "-q")
    commit_all(root, "fixture")
    repair(root, caplog)
    commit_all(root, "output of the first run")
    repair(root, caplog)
    commit_all(root, "output of the second run")


def test_a_genome_change_picks_the_scores_that_pin_its_version(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture,
) -> None:
    root = tmp_path / "grr"
    (
        a_grr()
        .with_resource(
            "genome(1.0)",
            a_reference_genome().with_chromosome("chr1", "A" * 100))
        .with_resource("pinned", _a_score("genome(1.0)"))
        .with_resource("other", _a_score("genome(2.0)"))
        .build_repo(root)
    )
    settled_grr(root, caplog)
    config = root / "genome(1.0)" / "genomic_resource.yaml"
    config.write_text(
        config.read_text() + "meta:\n  summary: edited genome\n")

    repair(root, caplog)

    assert picked_ids(caplog) == ["genome(1.0)", "pinned"]


def test_a_deleted_genome_version_picks_the_scores_that_name_its_id(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture,
) -> None:
    root = tmp_path / "grr"
    (
        a_grr()
        .with_resource(
            "genome(1.0)",
            a_reference_genome().with_chromosome("chr1", "A" * 100))
        .with_resource("latest", _a_score("genome"))
        .with_resource("pinned", _a_score("genome(1.0)"))
        .build_repo(root)
    )
    settled_grr(root, caplog)
    # A full run of two versions of one genome fails: add the second
    # version to a settled GRR, so that a narrowed run builds it alone.
    (
        a_grr()
        .with_resource(
            "genome(2.0)",
            a_reference_genome().with_chromosome("chr1", "C" * 100))
        .build_repo(tmp_path / "second")
    )
    shutil.copytree(tmp_path / "second" / "genome(2.0)", root / "genome(2.0)")
    commit_all(root, "add genome(2.0)")
    repair(root, caplog)
    commit_all(root, "output of the run")
    repair(root, caplog)
    commit_all(root, "output of the next run")
    git(root, "rm", "-q", "-r", "genome(2.0)")
    commit_all(root, "delete genome(2.0)")

    mode_of_any_exit(root, caplog)

    # The id ``genome`` names version 1.0 again.
    assert picked_ids(caplog) == ["latest"]


def test_a_score_change_picks_the_pipeline_whose_page_reads_it(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture,
) -> None:
    root = build_grr(tmp_path / "grr")
    (
        a_grr()
        .with_resource(
            "pipeline",
            an_annotation_pipeline().with_annotator("position_score", "s1"))
        .build_repo(tmp_path / "second")
    )
    shutil.copytree(tmp_path / "second" / "pipeline", root / "pipeline")
    settled_grr(root, caplog)
    settled = repair(root, caplog)
    config = root / "s1" / "genomic_resource.yaml"
    config.write_text(
        config.read_text().replace(
            "meta:\n", "meta:\n  summary: edited score\n"))

    repair(root, caplog)

    assert picked(settled) == 0
    assert picked_ids(caplog) == ["pipeline", "s1"]


def test_an_edit_of_a_resource_at_the_grr_root_picks_it(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture,
) -> None:
    root = tmp_path / "grr"
    a_basic_resource().build_resource(root)
    settled_grr(root, caplog)
    # The repository-wide files at the root belong to the resource too,
    # so the output of the second run picks it one more time.
    repair(root, caplog)
    commit_all(root, "output of the third run")
    settled = repair(root, caplog)
    config = root / "genomic_resource.yaml"
    config.write_text(config.read_text() + "meta:\n  summary: edited\n")

    mode = repair(root, caplog)

    assert picked(settled) == 0
    # The root resource has the id "": the mode line counts it.
    assert picked(mode) == 1


def test_a_deleted_score_picks_the_pipeline_that_names_it(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture,
) -> None:
    root = build_grr(tmp_path / "grr")
    (
        a_grr()
        .with_resource(
            "pipeline",
            an_annotation_pipeline().with_annotator("position_score", "s2"))
        .build_repo(tmp_path / "second")
    )
    shutil.copytree(tmp_path / "second" / "pipeline", root / "pipeline")
    settled_grr(root, caplog)
    settled = repair(root, caplog)
    git(root, "rm", "-q", "-r", "s2")
    commit_all(root, "delete s2")

    mode_of_any_exit(root, caplog)

    assert picked(settled) == 0
    assert picked_ids(caplog) == ["pipeline"]


def test_a_genome_that_changes_its_type_picks_the_scores_that_name_it(
    repaired_grr: pathlib.Path, caplog: pytest.LogCaptureFixture,
) -> None:
    config = repaired_grr / "g1" / "genomic_resource.yaml"
    config.write_text("type: basic\n")

    mode_of_any_exit(repaired_grr, caplog)

    assert picked_ids(caplog) == ["g1", "s1"]


def a_grr_with_a_pipeline(tmp_path: pathlib.Path) -> pathlib.Path:
    """Build the fixture GRR plus a pipeline, which has no page
    fingerprint."""
    root = build_grr(tmp_path / "grr")
    (
        a_grr()
        .with_resource(
            "pipeline",
            an_annotation_pipeline().with_annotator("position_score", "s1"))
        .build_repo(tmp_path / "second")
    )
    shutil.copytree(tmp_path / "second" / "pipeline", root / "pipeline")
    return root


def test_an_edit_of_a_file_in_a_directory_of_no_resource_picks_nothing(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture,
) -> None:
    root = a_grr_with_a_pipeline(tmp_path)
    readme = root / "docs" / "readme.md"
    readme.parent.mkdir()
    readme.write_text("first\n")
    settled_grr(root, caplog)
    settled = repair(root, caplog)
    readme.write_text("second\n")

    mode = repair(root, caplog)

    assert picked(settled) == 0
    assert picked(mode) == 0


def test_a_config_with_an_unhashable_type_still_repairs_the_others(
    repaired_grr: pathlib.Path, caplog: pytest.LogCaptureFixture,
) -> None:
    score = repaired_grr / "s1" / "genomic_resource.yaml"
    score.write_text(
        score.read_text().replace(
            "meta:\n", "meta:\n  summary: edited score\n"))
    config = repaired_grr / "basic" / "genomic_resource.yaml"
    config.write_text("type: [position_score]\n")

    mode_of_any_exit(repaired_grr, caplog)

    assert picked_ids(caplog) == ["basic", "s1"]


def test_a_config_with_an_unregistered_type_is_picked_with_any_change(
    repaired_grr: pathlib.Path, caplog: pytest.LogCaptureFixture,
) -> None:
    config = repaired_grr / "basic" / "genomic_resource.yaml"
    config.write_text("type: positon_score\n")
    commit_all(repaired_grr, "a typo in the type of basic")
    # A run with the typo fails and writes no baseline: move the baseline
    # to the commit of the typo by hand.
    baseline = json.loads(baseline_file(repaired_grr).read_text())
    baseline["commit"] = git(repaired_grr, "rev-parse", "HEAD").strip()
    baseline_file(repaired_grr).write_text(json.dumps(baseline))
    score = repaired_grr / "s1" / "genomic_resource.yaml"
    score.write_text(
        score.read_text().replace(
            "meta:\n", "meta:\n  summary: edited score\n"))

    mode_of_any_exit(repaired_grr, caplog)

    assert picked_ids(caplog) == ["basic", "s1"]


def count_calls(
    monkeypatch: pytest.MonkeyPatch, owner: object, name: str,
    calls: list[str],
) -> None:
    """Wrap ``owner.name`` so that each call appends ``name`` to ``calls``."""
    original = getattr(owner, name)

    def counted(*args: object, **kwargs: object) -> object:
        calls.append(name)
        return original(*args, **kwargs)

    monkeypatch.setattr(owner, name, counted)


def test_a_run_with_no_change_writes_no_repository_file(
    repaired_grr: pathlib.Path, caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    count_calls(
        monkeypatch, FsspecReadWriteProtocol, "get_all_resources", calls)
    count_calls(
        monkeypatch, FsspecReadWriteProtocol, "build_index_info", calls)
    count_calls(monkeypatch, cli_manifest, "_build_content_file", calls)
    count_calls(monkeypatch, cli_manifest, "_create_contents_db", calls)

    mode = repair(repaired_grr, caplog)

    assert picked(mode) == 0
    assert mode["total"] is None
    assert not calls, calls


def contents_ids(root: pathlib.Path) -> set[str]:
    """Return the full ids that ``.CONTENTS.json.gz`` lists."""
    with gzip.open(root / ".CONTENTS.json.gz", "rt") as infile:
        return {entry["full_id"] for entry in json.load(infile)}


def contents_db_ids(root: pathlib.Path, scratch: pathlib.Path) -> set[str]:
    """Return the full ids that ``.CONTENTS.sqlite3.gz`` lists."""
    database = scratch / "contents.sqlite3"
    with gzip.open(root / ".CONTENTS.sqlite3.gz", "rb") as infile:
        database.write_bytes(infile.read())
    conn = sqlite3.connect(database)
    try:
        rows = conn.execute("SELECT full_id FROM resource_labels").fetchall()
    finally:
        conn.close()
    return {full_id for (full_id,) in rows}


def index_links(root: pathlib.Path, full_id: str) -> bool:
    """Tell if the root ``index.html`` links the resource ``full_id``."""
    return f'href="{full_id}/index.html"' in (root / "index.html").read_text()


@pytest.mark.parametrize("deletion", ["committed", "work tree only"])
def test_a_deleted_resource_leaves_the_repository_files(
    repaired_grr: pathlib.Path, caplog: pytest.LogCaptureFixture,
    tmp_path: pathlib.Path, deletion: str,
) -> None:
    assert "basic" in contents_ids(repaired_grr)
    assert "basic" in contents_db_ids(repaired_grr, tmp_path)
    assert index_links(repaired_grr, "basic")
    shutil.rmtree(repaired_grr / "basic")
    if deletion == "committed":
        commit_all(repaired_grr, "delete basic")

    repair(repaired_grr, caplog)

    assert contents_ids(repaired_grr) == {"g1", "g2", "s1", "s2"}
    assert contents_db_ids(repaired_grr, tmp_path) == {"g1", "g2", "s1", "s2"}
    assert not index_links(repaired_grr, "basic")


def test_an_edit_of_the_about_page_source_rebuilds_the_about_page(
    repaired_grr: pathlib.Path, caplog: pytest.LogCaptureFixture,
) -> None:
    about = repaired_grr / "about.md"
    about.write_text("The first text.\n")
    commit_all(repaired_grr, "about")
    repair(repaired_grr, caplog)
    commit_all(repaired_grr, "output of the about run")
    about.write_text("The second text.\n")

    mode = repair(repaired_grr, caplog)

    assert picked(mode) == 0
    assert "The second text." in (repaired_grr / "about.html").read_text()


def test_a_new_resource_is_in_the_contents(
    repaired_grr: pathlib.Path, caplog: pytest.LogCaptureFixture,
    tmp_path: pathlib.Path,
) -> None:
    a_grr().with_resource("new", a_basic_resource()).build_repo(
        tmp_path / "second")
    shutil.copytree(tmp_path / "second" / "new", repaired_grr / "new")

    repair(repaired_grr, caplog)

    assert "new" in contents_ids(repaired_grr)


@pytest.mark.parametrize("name", [
    ".CONTENTS.json.gz", ".CONTENTS.sqlite3.gz", "index.html", "about.html",
    SQLITE_WASM_MODULE_PATH, ROBOTO_FONT_PATH,
])
def test_a_missing_repository_file_that_git_ignores_is_rebuilt(
    grr_dir: pathlib.Path, caplog: pytest.LogCaptureFixture, name: str,
) -> None:
    exclude = pathlib.Path(git(grr_dir, "rev-parse", "--git-path",
                               "info/exclude").strip())
    exclude = exclude if exclude.is_absolute() else grr_dir / exclude
    exclude.write_text(f"/{name}\n")
    repair(grr_dir, caplog)
    commit_all(grr_dir, "output of the first run")
    repair(grr_dir, caplog)
    commit_all(grr_dir, "output of the second run")
    (grr_dir / name).unlink()

    repair(grr_dir, caplog)

    assert (grr_dir / name).is_file()
