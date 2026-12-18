"""The stage ``Explore`` starts ``gain-explore-diagnose`` (gain#2697).

When the Bombadil summary writes ``reports/explore/exploration-new.md``,
the stage ``Explore`` of ``web_e2e/Jenkinsfile.e2e`` posts the file to
Zulip and starts the job ``gain-explore-diagnose`` with the number of
its own build. The guard reads the text of the Jenkinsfile: the gain CI
has no Jenkins to run the Groovy.

The CI images hold no Jenkinsfile: only a checkout runs the guard.
"""

import re

import pytest

from tests.test_python_image_pin import E2E_JENKINSFILE, read_or_skip

NEW_ERRORS_CHECK = "if (fileExists(newErrors))"
EXPLORE_ARCHIVE = "artifacts: 'reports/explore/**'"
BUILD_STEP = re.compile(r"(?<![\w.])build\(")
CATCH_ERROR = re.compile(r"catchError\(([^)]*)\)\s*\{")
UNSTABLE_STAGE_ARGS = re.compile(
    r"^\s*buildResult:\s*null,\s*stageResult:\s*'UNSTABLE',"
    r"\s*catchInterruptions:\s*false,?\s*$",
)


def closing_index(text: str, start: int) -> int:
    """Return the index of the bracket that closes ``text[start]``."""
    pairs = {"{": "}", "(": ")", "[": "]"}
    opening = text[start]
    closing = pairs[opening]
    depth = 0
    for index in range(start, len(text)):
        if text[index] == opening:
            depth += 1
        elif text[index] == closing:
            depth -= 1
            if depth == 0:
                return index
    raise ValueError(f"no {closing!r} closes the {opening!r} at {start}")


def block_after(text: str, marker: str) -> tuple[int, int]:
    """Return the span of the ``{...}`` body that follows ``marker``."""
    start = text.index("{", text.index(marker))
    return start, closing_index(text, start) + 1


def explore_stage(jenkinsfile: str) -> str:
    start, end = block_after(jenkinsfile, "stage('Explore')")
    return jenkinsfile[start:end]


def build_step(stage: str) -> tuple[int, str]:
    """Return the position and the text of the one ``build`` step."""
    found = list(BUILD_STEP.finditer(stage))
    assert len(found) == 1, (
        f"expected one build( step in the stage Explore, found {len(found)}")
    paren = found[0].end() - 1
    return found[0].start(), stage[paren:closing_index(stage, paren) + 1]


def placement_problems(stage: str) -> list[str]:
    """Name each rule that the place of the ``build`` step breaks."""
    position, _ = build_step(stage)
    problems = []
    if position < stage.index(EXPLORE_ARCHIVE):
        problems.append("the build step comes before archiveArtifacts")
    body_start, body_end = block_after(stage, NEW_ERRORS_CHECK)
    if not body_start < position < body_end:
        problems.append(
            "the build step is outside the if (fileExists(newErrors)) body")
    return problems


BUILD_AFTER_THE_IF_BLOCK = """{
    archiveArtifacts(
        artifacts: 'reports/explore/**',
    )
    if (fileExists(newErrors)) {
        zulipSend(topic: "${env.JOB_NAME}")
    }
    build(job: 'gain-explore-diagnose')
}"""


def test_a_build_step_after_the_closing_brace_is_reported() -> None:
    """A step after the body of the file check is outside of it."""
    assert placement_problems(BUILD_AFTER_THE_IF_BLOCK) == [
        "the build step is outside the if (fileExists(newErrors)) body"]


BUILD_BEFORE_THE_ARCHIVE = """{
    if (fileExists(newErrors)) {
        build(job: 'gain-explore-diagnose')
    }
    archiveArtifacts(
        artifacts: 'reports/explore/**',
    )
}"""


def test_a_build_step_before_archive_artifacts_is_reported() -> None:
    """The job reads the archived summary, so the archive comes first."""
    assert placement_problems(BUILD_BEFORE_THE_ARCHIVE) == [
        "the build step comes before archiveArtifacts"]


@pytest.fixture(name="stage")
def fixture_stage() -> str:
    return explore_stage(read_or_skip(E2E_JENKINSFILE))


def test_explore_starts_the_diagnose_job_with_its_build_number(
    stage: str,
) -> None:
    """The step starts the job, does not wait and does not propagate."""
    _, step = build_step(stage)

    assert re.search(r"job:\s*'gain-explore-diagnose'", step), step
    assert re.search(r"wait:\s*false", step), step
    assert re.search(r"propagate:\s*false", step), step
    assert re.search(
        r"string\(\s*name:\s*'UPSTREAM_BUILD',\s*"
        r"value:\s*env\.BUILD_NUMBER\s*,?\s*\)",
        step,
    ), step


def test_explore_starts_the_job_after_the_archive_and_only_on_new_errors(
    stage: str,
) -> None:
    """The step follows archiveArtifacts, in the body of the file check."""
    assert placement_problems(stage) == []


def parameter_names(step: str) -> list[str]:
    """Return the name of each parameter in the list of a build step.

    The list can hold calls, such as ``string(name: ...)``, and maps, such
    as ``[$class: 'BooleanParameterValue', name: ...]``.
    """
    start = step.index("[", step.index("parameters:"))
    parameters = step[start:closing_index(step, start) + 1]
    return re.findall(r"\bname:\s*['\"]([^'\"]*)['\"]", parameters)


MAP_PARAMETER_STEP = """build(
    job: 'gain-explore-diagnose',
    parameters: [
        string(name: 'UPSTREAM_BUILD', value: env.BUILD_NUMBER),
        [$class: 'BooleanParameterValue', name: 'DRY_RUN', value: false],
    ],
)"""


def test_a_map_parameter_is_counted() -> None:
    """A map entry in the list is a parameter too."""
    assert parameter_names(MAP_PARAMETER_STEP) == [
        "UPSTREAM_BUILD", "DRY_RUN"]


def test_explore_passes_only_the_upstream_build(stage: str) -> None:
    """The job definition owns DRY_RUN, REPLAY_FIXTURE and SELF_TEST."""
    _, step = build_step(stage)

    assert parameter_names(step) == ["UPSTREAM_BUILD"]


def enclosing_catch_errors(
    stage: str, position: int,
) -> list[tuple[str, int, int]]:
    """Return the arguments and the body span of each enclosing catchError.

    The list goes from the outermost block to the innermost block.
    """
    enclosing = []
    for match in CATCH_ERROR.finditer(stage):
        body_end = closing_index(stage, match.end() - 1)
        if match.end() <= position < body_end:
            enclosing.append((match.group(1), match.end(), body_end))
    return enclosing


def catch_error_problems(stage: str) -> list[str]:
    """Name each rule that the catchError of the ``build`` step breaks.

    A failure of ``zulipSend`` skips the rest of the innermost catchError
    that holds it. So that catchError must not hold the build step.
    """
    position, _ = build_step(stage)
    enclosing = enclosing_catch_errors(stage, position)
    if not enclosing:
        return ["no catchError block holds the build step"]
    problems = []
    arguments, body_start, body_end = enclosing[-1]
    if not UNSTABLE_STAGE_ARGS.match(arguments):
        problems.append(
            f"the catchError of the build step has the arguments {arguments}")
    if "zulipSend" in stage[body_start:body_end]:
        problems.append("the catchError of the build step holds zulipSend")
    for send in re.finditer(r"zulipSend\(", stage):
        around_send = enclosing_catch_errors(stage, send.start())
        if around_send and around_send[-1] in enclosing:
            problems.append(
                "the catchError that catches zulipSend holds the build step")
    return problems


BUILD_NESTED_IN_THE_ZULIP_CATCH_ERROR = """{
    if (fileExists(newErrors)) {
        catchError(buildResult: null, stageResult: 'UNSTABLE',
                   catchInterruptions: false) {
            zulipSend(topic: "${env.JOB_NAME}")
            catchError(buildResult: null, stageResult: 'UNSTABLE',
                       catchInterruptions: false) {
                build(job: 'gain-explore-diagnose')
            }
        }
    }
}"""


def test_a_build_step_nested_in_the_zulip_catch_error_is_reported() -> None:
    """A failed Zulip post skips the rest of its catchError body."""
    assert catch_error_problems(BUILD_NESTED_IN_THE_ZULIP_CATCH_ERROR) == [
        "the catchError that catches zulipSend holds the build step"]


def test_explore_starts_the_job_in_its_own_catch_error(stage: str) -> None:
    """A failed start marks the stage UNSTABLE and skips no Zulip post."""
    assert catch_error_problems(stage) == []
