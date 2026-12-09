# pylint: disable=W0621,C0116
"""``scripts/release_notes.py`` checks the release notes of a tag.

The ``Pre-flight: release notes`` stage of ``Jenkinsfile.release`` runs
``check <tag>`` on the ``changes.rst`` of ``origin/master``. The tests
run ``main(argv)`` on a small ``changes.rst`` in ``tmp_path``.
"""
import dataclasses
import email.message
import importlib.util
import io
import json
import pathlib
import re
import sys
import textwrap
import urllib.error
import urllib.request
from collections.abc import Callable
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


FAKE_GH_TOKEN = "fake-token-not-a-secret"  # ruff: ignore[hardcoded-password-string]
API = "https://api.github.com/repos/iossifovlab/gain"
TAG_URL = "https://github.com/iossifovlab/gain/releases/tag/2026.11.1"


@dataclasses.dataclass
class Call:
    method: str
    url: str
    payload: dict[str, object] | None
    authorization: str | None


class FakeResponse:
    def __init__(self, status: int, payload: dict[str, object]) -> None:
        self.status = status
        self._data = json.dumps(payload).encode()

    def read(self) -> bytes:
        return self._data

    def __enter__(self) -> "FakeResponse":
        return self

    def __exit__(self, *_: object) -> None:
        return None


class FakeGitHub:
    """Answer each request with the next status, as urlopen would.

    A status of 400 or more raises ``HTTPError``, as the real urlopen
    does. Each answer of 200 or 201 carries a release with the id 7.
    """

    def __init__(self, *statuses: int) -> None:
        self.statuses = list(statuses)
        self.calls: list[Call] = []

    def __call__(
        self, request: urllib.request.Request, **_: object,
    ) -> FakeResponse:
        data = request.data
        assert data is None or isinstance(data, bytes)
        self.calls.append(Call(
            request.get_method(), request.full_url,
            json.loads(data) if data else None,
            request.get_header("Authorization")))
        status = self.statuses.pop(0)
        if status >= 400:
            raise urllib.error.HTTPError(
                request.full_url, status, "fake", email.message.Message(),
                io.BytesIO(b"{}"))
        return FakeResponse(status, {"id": 7, "html_url": TAG_URL})


@pytest.fixture
def github(monkeypatch: pytest.MonkeyPatch) -> Callable[..., FakeGitHub]:
    monkeypatch.setenv("GH_TOKEN", FAKE_GH_TOKEN)

    def install(*statuses: int) -> FakeGitHub:
        fake = FakeGitHub(*statuses)
        monkeypatch.setattr(urllib.request, "urlopen", fake)
        return fake
    return install


def publish(release_notes: ModuleType, changes: pathlib.Path) -> int:
    return int(release_notes.main(
        ["publish", "2026.11.1", "--changes", str(changes)]))


def test_publish_creates_a_release_that_does_not_exist(
    release_notes: ModuleType, changes: pathlib.Path,
    github: Callable[..., FakeGitHub],
) -> None:
    fake = github(404, 201)

    code = publish(release_notes, changes)

    assert code == 0
    assert [(call.method, call.url) for call in fake.calls] == [
        ("GET", f"{API}/releases/tags/2026.11.1"),
        ("POST", f"{API}/releases"),
    ]
    assert fake.calls[1].payload == {
        "tag_name": "2026.11.1",
        "name": "2026.11.1",
        "body": "- Annotation: a new annotator.\n",
    }
    assert all(
        call.authorization == f"Bearer {FAKE_GH_TOKEN}"
        for call in fake.calls)


def test_publish_updates_the_release_that_exists(
    release_notes: ModuleType, changes: pathlib.Path,
    github: Callable[..., FakeGitHub],
) -> None:
    fake = github(200, 200)

    code = publish(release_notes, changes)

    assert code == 0
    assert [(call.method, call.url) for call in fake.calls] == [
        ("GET", f"{API}/releases/tags/2026.11.1"),
        ("PATCH", f"{API}/releases/7"),
    ]
    # The PATCH keeps the title of the release.
    assert fake.calls[1].payload == {
        "body": "- Annotation: a new annotator.\n",
    }


@pytest.mark.parametrize("status", [401, 403])
def test_publish_names_gh_token_when_github_rejects_it(
    release_notes: ModuleType, changes: pathlib.Path,
    github: Callable[..., FakeGitHub], capsys: pytest.CaptureFixture[str],
    status: int,
) -> None:
    fake = github(status)

    code = publish(release_notes, changes)

    assert code != 0
    assert len(fake.calls) == 1
    captured = capsys.readouterr()
    assert "GH_TOKEN" in captured.err
    assert str(status) in captured.err
    assert captured.out == ""


@pytest.mark.parametrize("token", [None, ""], ids=["unset", "empty"])
def test_publish_without_gh_token_calls_no_api(
    release_notes: ModuleType, changes: pathlib.Path,
    github: Callable[..., FakeGitHub], monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str], token: str | None,
) -> None:
    fake = github()
    if token is None:
        monkeypatch.delenv("GH_TOKEN")
    else:
        monkeypatch.setenv("GH_TOKEN", token)

    code = publish(release_notes, changes)

    assert code != 0
    assert fake.calls == []
    captured = capsys.readouterr()
    assert "GH_TOKEN" in captured.err
    assert captured.out == ""


@pytest.mark.parametrize(
    ("statuses", "method"),
    [((500,), "GET"), ((404, 422), "POST"), ((200, 500), "PATCH")],
    ids=["get-500", "post-422", "patch-500"])
def test_publish_stops_on_an_unexpected_status(
    release_notes: ModuleType, changes: pathlib.Path,
    github: Callable[..., FakeGitHub], capsys: pytest.CaptureFixture[str],
    statuses: tuple[int, ...], method: str,
) -> None:
    fake = github(*statuses)

    code = publish(release_notes, changes)

    assert code != 0
    assert len(fake.calls) == len(statuses)
    captured = capsys.readouterr()
    assert f"{method} " in captured.err
    assert f"HTTP {statuses[-1]}" in captured.err
    assert captured.out == ""


@pytest.mark.parametrize("failure", [
    urllib.error.URLError("no route to host"),
    TimeoutError("timed out"),
    json.JSONDecodeError("Expecting value", "<html>", 0),
], ids=["network", "timeout", "not-json"])
def test_publish_reports_a_failed_call_in_one_line(
    release_notes: ModuleType, changes: pathlib.Path,
    github: Callable[..., FakeGitHub], monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str], failure: Exception,
) -> None:
    github()

    def fail(*_: object, **__: object) -> FakeResponse:
        raise failure
    monkeypatch.setattr(urllib.request, "urlopen", fail)

    code = publish(release_notes, changes)

    assert code == 1
    captured = capsys.readouterr()
    assert captured.err.startswith("release notes: GET ")
    assert "Traceback" not in captured.err
    assert captured.out == ""


def test_publish_prints_the_body_alone_and_the_url_to_stderr(
    release_notes: ModuleType, changes: pathlib.Path,
    github: Callable[..., FakeGitHub], capsys: pytest.CaptureFixture[str],
) -> None:
    github(404, 201)

    publish(release_notes, changes)

    captured = capsys.readouterr()
    # The stage writes stdout to release-notes.md: stdout is the body.
    assert captured.out == "- Annotation: a new annotator.\n"
    assert TAG_URL in captured.err
    assert "created" in captured.err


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


def publish_branches(body: str) -> tuple[str, str]:
    """Return the DRY_RUN branch and the other branch of the publish."""
    branch = re.search(
        r'if \[ "\$DRY_RUN" = true \]; then(?P<dry>.*?)\belse\b'
        r"(?P<real>.*?)\bfi\b", body, flags=re.DOTALL)
    assert branch is not None
    return branch.group("dry"), branch.group("real")


PUBLISH_CALL = r"/usr/bin/python3 \S*release_notes\.py publish \S+"


def test_publish_stage_runs_a_dry_run_publish_with_the_system_python() -> None:
    body = stage_body(require(JENKINSFILE), PUBLISH_STAGE)

    dry, _ = publish_branches(body)
    assert re.search(PUBLISH_CALL + " --dry-run", dry)


def test_publish_stage_publishes_without_dry_run_in_a_real_build() -> None:
    body = stage_body(require(JENKINSFILE), PUBLISH_STAGE)

    _, real = publish_branches(body)
    assert re.search(PUBLISH_CALL, real)
    assert "--dry-run" not in real
    assert "DRY_RUN=${params.DRY_RUN}" in body


def test_publish_stage_binds_the_github_token_to_gh_token() -> None:
    body = stage_body(require(JENKINSFILE), PUBLISH_STAGE)

    binding = re.search(
        r"string\(\s*credentialsId: 'github-token-iossifovlab',"
        r"\s*variable: 'GH_TOKEN',?\s*\)", body)
    assert binding is not None
    assert binding.end() < body.index("release_notes.py publish")


def test_publish_stage_binds_the_github_token_only_in_a_real_build() -> None:
    body = stage_body(require(JENKINSFILE), PUBLISH_STAGE)

    assert re.search(
        r"params\.DRY_RUN \? \[\] : \[string\(\s*"
        r"credentialsId: 'github-token-iossifovlab',", body)


def join_literals(text: str) -> str:
    """Join the Groovy string literals that ``+`` concatenates."""
    return re.sub(r"['\"]\s*\+\s*['\"]", "", text)


def release_notes_note(body: str) -> str:
    """Return the joined literals of the assignment of the note."""
    assignment = re.search(
        r"env\.RELEASE_NOTES_NOTE =(.*?)\n\s*\}", body, flags=re.DOTALL)
    assert assignment is not None
    return join_literals(assignment.group(1))


def test_publish_note_names_the_repair_command() -> None:
    body = stage_body(require(JENKINSFILE), PUBLISH_STAGE)

    note = release_notes_note(body)
    assert "release_notes.py publish" in note
    assert "GH_TOKEN" in note
    assert "master" in note
    assert "was not rendered" not in note


def test_publish_note_of_a_dry_run_names_no_repair_command() -> None:
    body = stage_body(require(JENKINSFILE), PUBLISH_STAGE)

    note = release_notes_note(body)
    # The note is `params.DRY_RUN ? <dry note> : <real note>`.
    assert note.lstrip().startswith("params.DRY_RUN ?")
    dry_note = re.split(r"['\"]\s*:\s*\n", note, maxsplit=1)[0]
    assert "failed" in dry_note
    assert "release_notes.py publish" not in dry_note
    assert "GH_TOKEN" not in dry_note


def test_notify_links_the_release_only_after_a_successful_publish() -> None:
    text = require(JENKINSFILE)
    publish_body = stage_body(text, PUBLISH_STAGE)
    notify = stage_body(text, "Notify")

    # A successful real publish sets the flag, after the publish and
    # inside the catchError block.
    flag = "env.GITHUB_RELEASE_PUBLISHED = 'true'"
    catch_error = re.search(r"catchError\([^)]*\)\s*\{", publish_body)
    assert catch_error is not None
    end = block_end(publish_body, catch_error.end() - 1)
    assert (publish_body.index("release_notes.py publish")
            < publish_body.index(flag) < end)
    # Notify adds the URL in its real-release branch, under the flag.
    real_branch = join_literals(notify[notify.index("} else {"):])
    link = re.search(
        r"if \(env\.GITHUB_RELEASE_PUBLISHED == 'true'\) \{[^}]*"
        r"https://github\.com/iossifovlab/gain/releases/tag/"
        r"\$\{env\.TAG_NAME\}", real_branch)
    assert link is not None
    assert notify.count("github.com/iossifovlab/gain/releases/tag/") == 1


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


ROOT_JENKINSFILE = REPO_ROOT / "Jenkinsfile"
TAG_TRIGGER_PHRASES = [
    "lands here as a multibranch",
    "kicked off downstream",
    "after the dispatcher fires",
    "fires the real release on its own",
    "dispatcher fires us",
    "Defense-in-depth: the dispatcher",
    "stage when a CalVer",
]


@pytest.mark.parametrize("phrase", TAG_TRIGGER_PHRASES)
def test_no_text_says_a_pushed_tag_starts_the_release(phrase: str) -> None:
    # The organization folder builds no tags: the operator starts
    # gain-release by hand (gain#2368).
    require(JENKINSFILE)
    for path in (ROOT_JENKINSFILE, RELEASE_JOB, JENKINSFILE):
        assert phrase.lower() not in path.read_text().lower(), path.name
