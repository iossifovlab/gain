# pylint: disable=C0114,C0116
"""Text guards on the CI files that run the ``torch`` backend (ADR 0047).

The ``gain-spliceai-integration`` job runs only when a change matches its
path filter, so a branch build can skip it. These checks read the job's
``Jenkinsfile.integration`` and the spliceai ``Dockerfile`` instead, so a
change that drops the ``torch`` tier or PyTorch from the image fails the
fast suite.
"""
import pathlib
import re

PLUGIN_DIR = pathlib.Path(__file__).resolve().parent.parent
JENKINSFILE = PLUGIN_DIR / "Jenkinsfile.integration"
DOCKERFILE = PLUGIN_DIR / "Dockerfile"


def _integration_script() -> str:
    """The shell script of the ``Integration tests`` stage."""
    text = JENKINSFILE.read_text()
    start = text.index("stage('Integration tests')")
    return text[start:text.index("stage('Conda package')", start)]


def test_the_integration_job_runs_a_torch_tier() -> None:
    script = _integration_script()

    tier = script[script.index("-e SPLICEAI_BACKEND=torch"):]
    assert "--junitprefix=torch" in tier
    assert "--junitxml=/reports/pytest-torch.xml" in tier
    assert "torch_exit=$?" in tier


def test_the_torch_exit_code_is_in_the_combined_result() -> None:
    script = _integration_script()

    combined = script[script.index('echo "integration tiers:'):]
    assert "torch=$torch_exit" in combined
    assert '[ "$torch_exit" -eq 0 ]' in combined


def test_the_integration_job_has_four_hours() -> None:
    timeouts = re.findall(
        r"timeout\(time: (\d+), unit: '(\w+)'\)", JENKINSFILE.read_text())

    assert timeouts == [("4", "HOURS")]


def test_the_integration_job_excludes_dory() -> None:
    # dory cannot finish the four backend tiers in the 4-hour timeout
    # (gain#2630). The post blocks keep their own node('builder').
    text = JENKINSFILE.read_text()
    pipeline = text[text.index("\npipeline {"):]
    agents = re.findall(r"^    agent \{ label '([^']*)' \}$", pipeline,
                        re.MULTILINE)

    assert agents == ["builder && !dory"]


def test_the_image_installs_torch_by_default() -> None:
    text = DOCKERFILE.read_text()

    assert re.search(r"^ARG TORCH=1$", text, re.MULTILINE)
    # One logical line for each command: join the continued lines.
    commands = text.replace("\\\n", " ").splitlines()
    syncs = [command for command in commands if "uv sync " in command]
    assert len(syncs) == 2
    for sync in syncs:
        assert '$([ "$TORCH" = 1 ] && echo --extra torch)' in sync


def test_an_image_without_torch_expects_no_torch() -> None:
    text = DOCKERFILE.read_text()

    stage = text[text.index("FROM build AS torch-0"):]
    assert "ENV SPLICEAI_EXPECT_NO_TORCH=1" in stage.split("FROM", 2)[1]
    assert text.rstrip().endswith("FROM torch-${TORCH}")
