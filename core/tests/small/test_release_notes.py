# pylint: disable=W0621,C0116
"""``scripts/release_notes.py`` checks the release notes of a tag.

The ``Pre-flight: release notes`` stage of ``Jenkinsfile.release`` runs
``check <tag>`` on the ``changes.rst`` of ``origin/master``. The tests
run ``main(argv)`` on a small ``changes.rst`` in ``tmp_path``.
"""
import importlib.util
import pathlib
import re
import sys
import textwrap
import urllib.request
from types import ModuleType

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "release_notes.py"

CHANGES = textwrap.dedent("""\
    Release Notes
    =============

    * 2026.11.1
        * Annotation: a new annotator.

    * 2026.11.0
        * GRR: a new statistic.
""")


@pytest.fixture(scope="module")
def release_notes() -> ModuleType:
    if not SCRIPT.exists():
        pytest.fail(f"{SCRIPT} is missing")
    spec = importlib.util.spec_from_file_location("release_notes", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def changes(tmp_path: pathlib.Path) -> pathlib.Path:
    path = tmp_path / "changes.rst"
    path.write_text(CHANGES)
    return path


def test_check_passes_when_the_tag_is_the_first_section(
    release_notes: ModuleType, changes: pathlib.Path,
) -> None:
    assert release_notes.main(
        ["check", "2026.11.1", "--changes", str(changes)]) == 0


def test_check_fails_when_the_tag_is_in_a_later_section(
    release_notes: ModuleType, changes: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    code = release_notes.main(
        ["check", "2026.11.0", "--changes", str(changes)])

    assert code != 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 1
    assert "2026.11.0" in lines[0]
    assert "2026.11.1" in lines[0]


def test_check_fails_when_the_tag_is_not_in_the_file(
    release_notes: ModuleType, changes: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    code = release_notes.main(
        ["check", "2026.12.0", "--changes", str(changes)])

    assert code != 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 1
    assert "2026.12.0" in lines[0]
    assert "2026.11.1" in lines[0]


def test_check_ignores_a_nested_bullet_that_looks_like_a_version(
    release_notes: ModuleType, tmp_path: pathlib.Path,
) -> None:
    changes = tmp_path / "changes.rst"
    changes.write_text(textwrap.dedent("""\
        Release Notes
        =============

          * 2026.12.0

        * 2026.11.1
            * Annotation: a new annotator.
    """))

    assert release_notes.main(
        ["check", "2026.11.1", "--changes", str(changes)]) == 0


def test_check_fails_when_the_first_heading_is_not_a_bare_version(
    release_notes: ModuleType, tmp_path: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    changes = tmp_path / "changes.rst"
    changes.write_text(textwrap.dedent("""\
        Release Notes
        =============

        * 2026.12.0 (draft)

        * 2026.11.1
            * Annotation: a new annotator.
    """))

    code = release_notes.main(
        ["check", "2026.11.1", "--changes", str(changes)])

    assert code != 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 1
    assert "2026.12.0 (draft)" in lines[0]


def test_check_fails_when_the_file_has_no_section(
    release_notes: ModuleType, tmp_path: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    changes = tmp_path / "changes.rst"
    changes.write_text(textwrap.dedent("""\
        Release Notes
        =============

          * 2026.11.1
              * Annotation: a new annotator.
    """))

    code = release_notes.main(
        ["check", "2026.11.1", "--changes", str(changes)])

    assert code != 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 1
    assert "2026.11.1" in lines[0]
    assert "no section" in lines[0]


def test_check_reads_docs_source_changes_rst_by_default(
    release_notes: ModuleType, tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The Jenkins stage runs `check <tag>` without --changes.
    changes = tmp_path / "docs" / "source" / "changes.rst"
    changes.parent.mkdir(parents=True)
    changes.write_text(CHANGES)
    monkeypatch.chdir(tmp_path)

    assert release_notes.main(["check", "2026.11.1"]) == 0
    assert release_notes.main(["check", "2026.11.0"]) != 0


# A frozen copy of the 2026.11.1 section of docs/source/changes.rst.
# The two query links wrap inside their URLs.
RELEASE_2026_11_1 = """\
Release Notes
=============

* 2026.11.1
    * Annotation: the new ``binning_tracks_annotator`` takes a
      ``binners:`` list spelled as a ``binning_tool`` run definition and
      gives each track as one attribute of every annotatable, named
      ``<prefix>_<binner_index>_<track_index>``. Gene and genomic scores
      parse ``default_annotation`` the same way, so a gene score honours
      ``aggregator:`` and ``name:``, a genomic score honours
      ``description:``, and an unknown ``source`` is refused.
    * ``binning_tool``: ``gain.binning`` is a public Python API that
      builds a ``fragment_score_binner`` entry from dicts or spec
      classes such as ``FragmentEntry`` and answers ``cell_groups`` and
      ``fragment_tracks`` without a run. A fragment resource without a
      ``sample_id`` label bins over its whole cell table with a warning
      instead of failing.
    * GRR: the statistics of a reference genome are stored in one
      ``statistics/reference_genome.json`` instead of one YAML file per
      contig, so a genome built before this shows "Statistics not
      computed." until ``grr_manage resource-stats -f`` rebuilds it.
      ``pandas>=3.1`` is required, so a gene score statistics hash no
      longer depends on the pandas version. A remote tabix or VCF index
      is fetched into a temporary directory instead of the working
      directory, where a later open of the same file name read the wrong
      index.
    * Task graph: a dask config that still holds ``dae_named_cluster``
      is refused with an error that names ``gain_named_cluster``; the
      named clusters page has a migration note.
    * gainweb: login, registration, the editor attribute and aggregator
      endpoints and a pipeline update with an unknown id answer 400
      instead of 500, a temporary pipeline file is named by the session
      id alone, and the status bar shows a placeholder while the
      pipeline status loads. ``web_ui`` moves to Angular 22, TypeScript
      6.0, monaco-editor 0.57 and ESLint 9.
    * Docs: the Python binning chapter has an introduction and topic
      pages, including a reference page for ``gain.binning``, and the
      README shows the PyPI, bioconda and coverage badges.
    * **Issues closed in this release:** `all issues
      <https://github.com/iossifovlab/gain/issues?q=is%3Aissue+is%3Aclos
      ed+reason%3Acompleted+closed%3A2026-11-03T07%3A54%3A24Z..2026-11-1
      0T14%3A53%3A04Z>`__, `bug issues
      <https://github.com/iossifovlab/gain/issues?q=is%3Aissue+label%3Ab
      ug+is%3Aclosed+reason%3Acompleted+closed%3A2026-11-03T07%3A54%3A24
      Z..2026-11-10T14%3A53%3A04Z>`__.

* 2026.11.0
    * GRR: a new statistic.
"""

ALL_ISSUES_URL = (
    "https://github.com/iossifovlab/gain/issues?q=is%3Aissue+is%3Aclos"
    "ed+reason%3Acompleted+closed%3A2026-11-03T07%3A54%3A24Z..2026-11-1"
    "0T14%3A53%3A04Z")
BUG_ISSUES_URL = (
    "https://github.com/iossifovlab/gain/issues?q=is%3Aissue+label%3Ab"
    "ug+is%3Aclosed+reason%3Acompleted+closed%3A2026-11-03T07%3A54%3A24"
    "Z..2026-11-10T14%3A53%3A04Z")


def test_markdown_turns_the_query_links_into_markdown_links(
    release_notes: ModuleType,
) -> None:
    markdown = release_notes.to_markdown(RELEASE_2026_11_1, "2026.11.1")

    assert f"[all issues]({ALL_ISSUES_URL})" in markdown
    assert f"[bug issues]({BUG_ISSUES_URL})" in markdown


def test_markdown_turns_each_literal_into_a_code_span(
    release_notes: ModuleType,
) -> None:
    literals = re.findall(r"``([^`]+)``", RELEASE_2026_11_1)

    markdown = release_notes.to_markdown(RELEASE_2026_11_1, "2026.11.1")

    assert "``" not in markdown
    for literal in literals:
        assert f"`{literal}`" in markdown


def test_markdown_drops_the_heading_line(
    release_notes: ModuleType,
) -> None:
    markdown = release_notes.to_markdown(RELEASE_2026_11_1, "2026.11.1")

    assert "2026.11.1" not in markdown
    assert "Release Notes" not in markdown


def test_markdown_starts_each_level_0_bullet_with_a_dash(
    release_notes: ModuleType,
) -> None:
    markdown = release_notes.to_markdown(RELEASE_2026_11_1, "2026.11.1")

    lines = markdown.splitlines()
    assert len(lines) == 7
    assert [line[:2] for line in lines] == ["- "] * 7
    assert lines[0].startswith("- Annotation: ")
    assert lines[6].startswith("- **Issues closed in this release:** ")


def test_markdown_nests_a_nested_bullet(release_notes: ModuleType) -> None:
    text = textwrap.dedent("""\
        * 2026.12.0
            * GRR: two changes
              that wrap.

                * The first change.
                * The second change
                  wraps too.
            * Docs: a new page.
    """)

    markdown = release_notes.to_markdown(text, "2026.12.0")

    assert markdown == (
        "- GRR: two changes that wrap.\n"
        "  - The first change.\n"
        "  - The second change wraps too.\n"
        "- Docs: a new page.\n"
    )


def test_markdown_renders_a_section_that_is_not_the_first(
    release_notes: ModuleType,
) -> None:
    markdown = release_notes.to_markdown(RELEASE_2026_11_1, "2026.11.0")

    assert markdown == "- GRR: a new statistic.\n"


def test_markdown_links_an_issue_role_to_the_issue(
    release_notes: ModuleType,
) -> None:
    text = textwrap.dedent("""\
        * 2026.12.0
            * GRR: a fix, see :issue:`2366`.
    """)

    markdown = release_notes.to_markdown(text, "2026.12.0")

    assert markdown == (
        "- GRR: a fix, see "
        "[#2366](https://github.com/iossifovlab/gain/issues/2366).\n"
    )


def test_markdown_keeps_the_text_before_the_first_bullet(
    release_notes: ModuleType,
) -> None:
    text = textwrap.dedent("""\
        * 2026.12.0
            This release drops
            ``Python 3.11``.

            * GRR: a new statistic.
    """)

    markdown = release_notes.to_markdown(text, "2026.12.0")

    assert markdown == (
        "This release drops `Python 3.11`.\n\n- GRR: a new statistic.\n")


def test_markdown_refuses_an_unknown_role_before_the_first_bullet(
    release_notes: ModuleType,
) -> None:
    text = textwrap.dedent("""\
        * 2026.12.0
            See :doc:`install`.

            * GRR: a new statistic.
    """)

    with pytest.raises(ValueError, match=":doc:"):
        release_notes.to_markdown(text, "2026.12.0")


def test_markdown_refuses_an_unknown_role(release_notes: ModuleType) -> None:
    text = textwrap.dedent("""\
        * 2026.12.0
            * Docs: see :doc:`binning`.
    """)

    with pytest.raises(ValueError, match=":doc:"):
        release_notes.to_markdown(text, "2026.12.0")


def test_markdown_command_prints_the_section(
    release_notes: ModuleType, changes: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    code = release_notes.main(
        ["markdown", "2026.11.0", "--changes", str(changes)])

    assert code == 0
    assert capsys.readouterr().out == "- GRR: a new statistic.\n"


def test_markdown_command_fails_on_a_missing_section(
    release_notes: ModuleType, changes: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    code = release_notes.main(
        ["markdown", "2026.12.0", "--changes", str(changes)])

    assert code != 0
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "2026.12.0" in captured.err


def test_publish_dry_run_prints_the_body_and_calls_no_network(
    release_notes: ModuleType, changes: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    calls: list[object] = []

    def record(*args: object, **_: object) -> None:
        calls.append(args)

    monkeypatch.setattr(urllib.request, "urlopen", record)
    # The module fixture loads the script once, before this patch, so
    # a ``from urllib.request import urlopen`` in it needs its own.
    monkeypatch.setattr(release_notes, "urlopen", record, raising=False)
    monkeypatch.delenv("GH_TOKEN", raising=False)

    code = release_notes.main(
        ["publish", "2026.11.1", "--dry-run", "--changes", str(changes)])

    assert code == 0
    assert calls == []
    captured = capsys.readouterr()
    # The stage writes stdout to release-notes.md: stdout is the body.
    assert captured.out == "- Annotation: a new annotator.\n"
    assert "2026.11.1" in captured.err
    assert "dry run" in captured.err


def test_publish_without_dry_run_fails(
    release_notes: ModuleType, changes: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    code = release_notes.main(
        ["publish", "2026.11.1", "--changes", str(changes)])

    assert code != 0
    assert "#2367" in capsys.readouterr().err


JENKINSFILE = REPO_ROOT / "Jenkinsfile.release"
RELEASE_JOB = REPO_ROOT / "jenkins-jobs" / "release.groovy"
STAGE = "Pre-flight: release notes"


def require(path: pathlib.Path) -> str:
    # The CI image has no Jenkinsfile.release: only a checkout runs this.
    if not path.exists():
        pytest.skip(f"{path} is not in this checkout")
    return path.read_text()


def stage_names(text: str) -> list[str]:
    return re.findall(r"^\s*stage\('([^']+)'\)", text, flags=re.MULTILINE)


def stage_body(text: str, stage: str) -> str:
    """Return the text from ``stage`` to the next stage."""
    start = text.index(f"stage('{stage}')")
    end = text.find("stage('", start + 1)
    return text[start:end if end != -1 else len(text)]


def test_stage_comes_right_after_the_tag_checkout() -> None:
    names = stage_names(require(JENKINSFILE))

    assert names[names.index("Validate + checkout tag") + 1] == STAGE


def test_stage_runs_the_script_with_the_system_python() -> None:
    body = stage_body(require(JENKINSFILE), STAGE)

    assert re.search(r"/usr/bin/python3 \S*release_notes\.py check", body)


def test_stage_runs_on_a_dry_run_too() -> None:
    body = stage_body(require(JENKINSFILE), STAGE)

    assert not re.search(r"when\s*\{[^}]*DRY_RUN", body)


@pytest.mark.parametrize("path", [
    "scripts/release_notes.py",
    "docs/source/changes.rst",
])
def test_stage_reads_the_file_from_origin_master(path: str) -> None:
    body = stage_body(require(JENKINSFILE), STAGE)

    assert f"git show origin/master:{path}" in body


def test_stage_aborts_with_error() -> None:
    body = stage_body(require(JENKINSFILE), STAGE)

    assert "error(" in body


def dry_run_description(path: pathlib.Path) -> str:
    # Join the concatenated literals of the description into one.
    text = re.sub(r"'\s*\+\s*'", "", require(path))
    after_name = text[text.index("'DRY_RUN'"):]
    description = re.search(r"'(Run every pre-flight[^']*)'", after_name)
    assert description is not None
    return description.group(1)


@pytest.mark.parametrize("path", [JENKINSFILE, RELEASE_JOB])
def test_dry_run_description_lists_the_release_notes(
    path: pathlib.Path,
) -> None:
    assert "release notes" in dry_run_description(path)


@pytest.mark.parametrize("path", [JENKINSFILE, RELEASE_JOB])
def test_dry_run_description_says_a_dry_run_renders_the_notes(
    path: pathlib.Path,
) -> None:
    assert "renders the release notes" in dry_run_description(path)


PUBLISH_STAGE = "Publish GitHub release"


def test_publish_stage_comes_after_the_install_smoke_before_notify() -> None:
    names = stage_names(require(JENKINSFILE))

    position = names.index(PUBLISH_STAGE)
    assert names[position - 1] == "Post-publish: install smoke"
    assert names[position + 1] == "Notify"


def test_publish_stage_runs_on_a_dry_run_too() -> None:
    body = stage_body(require(JENKINSFILE), PUBLISH_STAGE)

    assert not re.search(r"\bwhen\s*\{", body)


def test_publish_stage_body_is_inside_catch_error_unstable() -> None:
    body = stage_body(require(JENKINSFILE), PUBLISH_STAGE)

    catch_error = re.search(r"catchError\(([^)]*)\)\s*\{", body)
    assert catch_error is not None
    assert "buildResult: 'UNSTABLE'" in catch_error.group(1)
    start, end = catch_error.end() - 1, block_end(body, catch_error.end() - 1)
    assert start < body.index("release_notes.py publish") < end
    assert start < body.index("archiveArtifacts") < end


def block_end(text: str, open_brace: int) -> int:
    """Return the index of the brace that closes ``text[open_brace]``."""
    depth = 0
    for index in range(open_brace, len(text)):
        if text[index] == "{":
            depth += 1
        elif text[index] == "}":
            depth -= 1
            if depth == 0:
                return index
    raise AssertionError(f"no closing brace for {text[open_brace:][:40]}")


def test_notify_names_a_failed_publish_stage() -> None:
    text = require(JENKINSFILE)
    publish = stage_body(text, PUBLISH_STAGE)
    notify = stage_body(text, "Notify")

    assert "env.RELEASE_NOTES_NOTE =" in publish
    assert notify.count("env.RELEASE_NOTES_NOTE") >= 2


def test_publish_stage_runs_a_dry_run_publish_with_the_system_python() -> None:
    body = stage_body(require(JENKINSFILE), PUBLISH_STAGE)

    assert re.search(
        r"/usr/bin/python3 \S*release_notes\.py publish \S+ --dry-run", body)


@pytest.mark.parametrize("path", [
    "scripts/release_notes.py",
    "docs/source/changes.rst",
])
def test_publish_stage_reads_the_file_from_origin_master(path: str) -> None:
    body = stage_body(require(JENKINSFILE), PUBLISH_STAGE)

    assert f"git show origin/master:{path}" in body


def test_publish_stage_archives_the_release_notes() -> None:
    body = stage_body(require(JENKINSFILE), PUBLISH_STAGE)

    archive = re.search(r"archiveArtifacts\b[^\n]*", body)
    assert archive is not None
    assert "release-notes.md" in archive.group(0)
