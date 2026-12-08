# pylint: disable=W0621,C0116
"""The scripts that feed the dev conda channel on ``wheels.seqpipe.org``.

``scripts/conda_dev_channel_update.sh`` runs on the wheel host. It prunes
``<channel>/noarch/`` and indexes the channel. A stub index command keeps
the tests away from docker.

``scripts/conda_dev_channel_publish.sh`` runs on the Jenkins agent. Stub
``rsync`` and ``ssh`` first on ``PATH`` record their calls, so the tests
never reach the network.
"""
import os
import pathlib
import re
import shutil
import stat
import subprocess
import textwrap
import time

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
SCRIPTS = REPO_ROOT / "scripts"
UPDATE = SCRIPTS / "conda_dev_channel_update.sh"
PUBLISH = SCRIPTS / "conda_dev_channel_publish.sh"

DAY = 24 * 60 * 60


def bash() -> str:
    return shutil.which("bash") or "bash"


def make_file(path: pathlib.Path, age_days: float) -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(path.name)
    mtime = time.time() - age_days * DAY
    os.utime(path, (mtime, mtime))
    return path


def has_update_tools() -> bool:
    """Tell if the host has the GNU find and the flock of the update script.

    macOS has a BSD find without ``-printf`` and no ``flock``.
    """
    find = shutil.which("find")
    if shutil.which("flock") is None or find is None:
        return False
    version = subprocess.run(
        [find, "--version"], capture_output=True, text=True, check=False)
    return version.returncode == 0 and "GNU" in version.stdout


needs_update_tools = pytest.mark.skipif(
    not has_update_tools(),
    reason="the update script needs GNU find and flock")


@pytest.fixture
def channel(tmp_path: pathlib.Path) -> pathlib.Path:
    result = tmp_path / "conda-dev"
    (result / "noarch").mkdir(parents=True)
    return result


def run_update(
    channel: pathlib.Path, index_log: pathlib.Path,
) -> subprocess.CompletedProcess[str]:
    if not UPDATE.exists():
        pytest.fail(f"{UPDATE} is missing; the CI image must copy scripts/")
    index_command = f'echo "$1" >> {index_log}'
    return subprocess.run(
        [bash(), str(UPDATE), str(channel), index_command],
        capture_output=True, text=True, check=False)


def noarch_names(channel: pathlib.Path) -> set[str]:
    return {p.name for p in (channel / "noarch").iterdir()}


@needs_update_tools
def test_update_deletes_conda_files_older_than_30_days(
    channel: pathlib.Path, tmp_path: pathlib.Path,
) -> None:
    noarch = channel / "noarch"
    make_file(noarch / "gain-demo-annotator-2026.10.1-py_0.conda", 31)
    make_file(noarch / "gain-demo-annotator-2026.11.1-py_0.conda", 29)
    make_file(noarch / "gain-demo-annotator-2026.12.1-py_0.conda", 1)

    result = run_update(channel, tmp_path / "index.log")

    assert result.returncode == 0, result.stderr
    assert noarch_names(channel) == {
        "gain-demo-annotator-2026.11.1-py_0.conda",
        "gain-demo-annotator-2026.12.1-py_0.conda",
    }


@needs_update_tools
def test_update_keeps_the_newest_file_of_each_package_name(
    channel: pathlib.Path, tmp_path: pathlib.Path,
) -> None:
    noarch = channel / "noarch"
    make_file(noarch / "gain-demo-annotator-2026.10.1-py_0.conda", 50)
    make_file(noarch / "gain-demo-annotator-2026.10.2-py_0.conda", 40)
    make_file(noarch / "gain-core-2026.10.2-py_0.conda", 45)
    make_file(noarch / "gain-core-2026.12.1-py_0.conda", 1)

    result = run_update(channel, tmp_path / "index.log")

    assert result.returncode == 0, result.stderr
    assert noarch_names(channel) == {
        "gain-demo-annotator-2026.10.2-py_0.conda",
        "gain-core-2026.12.1-py_0.conda",
    }


@needs_update_tools
def test_update_keeps_the_file_with_the_newest_mtime_not_the_last_name(
    channel: pathlib.Path, tmp_path: pathlib.Path,
) -> None:
    # A rebuild of an older version has the newest mtime, and the dev
    # versions .dev9 and .dev10 sort the wrong way as text.
    noarch = channel / "noarch"
    make_file(noarch / "gain-core-2026.12.1.dev10-py_0.conda", 50)
    make_file(noarch / "gain-core-2026.12.1.dev9-py_0.conda", 40)
    make_file(noarch / "gain-demo-annotator-2026.12.1-py_0.conda", 45)
    make_file(noarch / "gain-demo-annotator-2026.10.1-py_0.conda", 35)

    result = run_update(channel, tmp_path / "index.log")

    assert result.returncode == 0, result.stderr
    assert noarch_names(channel) == {
        "gain-core-2026.12.1.dev9-py_0.conda",
        "gain-demo-annotator-2026.10.1-py_0.conda",
    }


@needs_update_tools
def test_update_deletes_only_conda_files_in_noarch(
    channel: pathlib.Path, tmp_path: pathlib.Path,
) -> None:
    noarch = channel / "noarch"
    make_file(noarch / "gain-core-2026.12.1-py_0.conda", 1)
    make_file(noarch / "repodata.json", 60)
    make_file(noarch / "gain-core-2026.09.1-py_0.tar.bz2", 60)
    outside = [
        make_file(channel / "gain-core-2026.09.1-py_0.conda", 60),
        make_file(channel / "linux-64" / "gain-core-2026.09.1-py_0.conda", 60),
        make_file(noarch / "sub" / "gain-core-2026.09.1-py_0.conda", 60),
    ]

    result = run_update(channel, tmp_path / "index.log")

    assert result.returncode == 0, result.stderr
    assert noarch_names(channel) == {
        "gain-core-2026.12.1-py_0.conda",
        "repodata.json",
        "gain-core-2026.09.1-py_0.tar.bz2",
        "sub",
    }
    assert all(path.exists() for path in outside)


@needs_update_tools
def test_update_creates_the_lock_file(
    channel: pathlib.Path, tmp_path: pathlib.Path,
) -> None:
    result = run_update(channel, tmp_path / "index.log")

    assert result.returncode == 0, result.stderr
    assert (channel / ".lock").is_file()


@needs_update_tools
def test_update_runs_the_index_command_one_time(
    channel: pathlib.Path, tmp_path: pathlib.Path,
) -> None:
    make_file(channel / "noarch" / "gain-core-2026.12.1-py_0.conda", 1)
    index_log = tmp_path / "index.log"

    result = run_update(channel, index_log)

    assert result.returncode == 0, result.stderr
    assert index_log.read_text().splitlines() == [str(channel.resolve())]


# Each stub writes its arguments, one per line, to <name>.args in
# STUB_LOG_DIR. The ssh stub also writes its stdin to ssh.stdin.
STUB = textwrap.dedent("""\
    #!/bin/sh
    name=$(basename "$0")
    printf '%s\\n' "$@" >> "$STUB_LOG_DIR/$name.args"
    echo --- >> "$STUB_LOG_DIR/$name.args"
    if [ "$name" = ssh ]; then cat >> "$STUB_LOG_DIR/ssh.stdin"; fi
""")

TARGET_HOST = "seqpipe@wheels.seqpipe.org"
REMOTE_CHANNEL = "/data/wheels/conda-dev"


@pytest.fixture
def stub_bin(tmp_path: pathlib.Path) -> pathlib.Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("rsync", "ssh", "docker"):
        stub = bin_dir / name
        stub.write_text(STUB)
        stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
    return bin_dir


def run_publish(
    stub_bin: pathlib.Path, files: list[pathlib.Path],
) -> subprocess.CompletedProcess[str]:
    if not PUBLISH.exists():
        pytest.fail(f"{PUBLISH} is missing; the CI image must copy scripts/")
    env = {
        "PATH": f"{stub_bin}{os.pathsep}{os.environ['PATH']}",
        "STUB_LOG_DIR": str(stub_bin),
    }
    return subprocess.run(
        [bash(), str(PUBLISH), *map(str, files)],
        env=env, capture_output=True, text=True, check=False)


def stub_calls(stub_bin: pathlib.Path, name: str) -> list[list[str]]:
    log = stub_bin / f"{name}.args"
    if not log.exists():
        return []
    calls = log.read_text().split("---\n")
    return [call.splitlines() for call in calls if call]


@needs_update_tools
def test_default_index_skips_the_entrypoint_of_the_image(
    channel: pathlib.Path, stub_bin: pathlib.Path,
) -> None:
    # The entrypoint of the micromamba image activates the base
    # environment at MAMBA_ROOT_PREFIX, which does not exist in the
    # container, and so stops the container before the index runs.
    env = {
        "PATH": f"{stub_bin}{os.pathsep}{os.environ['PATH']}",
        "STUB_LOG_DIR": str(stub_bin),
    }

    result = subprocess.run(
        [bash(), str(UPDATE), str(channel)],
        env=env, capture_output=True, text=True, check=False)

    assert result.returncode == 0, result.stderr
    calls = stub_calls(stub_bin, "docker")
    assert len(calls) == 1
    args = calls[0]
    entrypoint = args.index("--entrypoint")
    assert args[entrypoint + 1] == ""
    assert entrypoint < args.index("mambaorg/micromamba:2.3.2")


@pytest.fixture
def conda_files(tmp_path: pathlib.Path) -> list[pathlib.Path]:
    return [
        make_file(tmp_path / "dist" / name, 0)
        for name in (
            "gain-core-2026.12.1-py_0.conda",
            "gain-demo-annotator-2026.12.1-py_0.conda",
        )
    ]


def test_publish_copies_the_files_to_the_channel(
    stub_bin: pathlib.Path, conda_files: list[pathlib.Path],
) -> None:
    result = run_publish(stub_bin, conda_files)

    assert result.returncode == 0, result.stderr
    calls = stub_calls(stub_bin, "rsync")
    assert len(calls) == 1
    args = calls[0]
    assert args[-1] == f"{TARGET_HOST}:{REMOTE_CHANNEL}/noarch/"
    assert args[-1 - len(conda_files):-1] == [str(f) for f in conda_files]


def test_publish_runs_the_update_script_on_the_host(
    stub_bin: pathlib.Path, conda_files: list[pathlib.Path],
) -> None:
    result = run_publish(stub_bin, conda_files)

    assert result.returncode == 0, result.stderr
    calls = stub_calls(stub_bin, "ssh")
    assert len(calls) == 1
    args = calls[0]
    assert args[-5:] == [TARGET_HOST, "bash", "-s", "--", REMOTE_CHANNEL]
    assert (stub_bin / "ssh.stdin").read_text() == UPDATE.read_text()


JENKINSFILE = REPO_ROOT / "Jenkinsfile"
PUBLISH_STAGES = {
    "Conda packages": ("gain-core-", "gain-demo-annotator-"),
    "Core conda (docs-only)": ("gain-core-",),
}


def publish_calls() -> dict[str, tuple[str, str]]:
    """Map the stage of each publish call to its guard and its call line.

    The guard is the text from the last ``script {`` before the call to
    the call: the branch test and the ``catchError`` of the call.
    """
    text = JENKINSFILE.read_text()
    calls = {}
    for match in re.finditer(r"conda_dev_channel_publish\.sh", text):
        before = text[:match.start()]
        stage = re.findall(r"stage\('([^']+)'\)", before)[-1]
        guard = before[before.rindex("script {"):]
        line_end = text.index("\n", match.end())
        calls[stage] = (guard, text[match.start():line_end])
    return calls


@pytest.fixture
def jenkinsfile_calls() -> dict[str, tuple[str, str]]:
    # The CI image has no Jenkinsfile: only a checkout runs this.
    if not JENKINSFILE.exists():
        pytest.skip(f"{JENKINSFILE} is not in this checkout")
    return publish_calls()


def test_jenkinsfile_publishes_after_both_conda_stages(
    jenkinsfile_calls: dict[str, tuple[str, str]],
) -> None:
    assert set(jenkinsfile_calls) == set(PUBLISH_STAGES)
    for stage, packages in PUBLISH_STAGES.items():
        _, call = jenkinsfile_calls[stage]
        for package in packages:
            assert f"dist/conda/{package}" in call, stage


@pytest.mark.parametrize("stage", list(PUBLISH_STAGES))
def test_jenkinsfile_publishes_only_on_master(
    jenkinsfile_calls: dict[str, tuple[str, str]], stage: str,
) -> None:
    guard, _ = jenkinsfile_calls[stage]

    assert "if (env.BRANCH_NAME == 'master')" in guard
    assert "sshagent(credentials: ['wheels-seqpipe-ssh-key'])" in guard


@pytest.mark.parametrize("stage", list(PUBLISH_STAGES))
def test_jenkinsfile_failed_publish_gives_unstable(
    jenkinsfile_calls: dict[str, tuple[str, str]], stage: str,
) -> None:
    guard, _ = jenkinsfile_calls[stage]

    assert re.search(r"catchError\(\s*buildResult: 'UNSTABLE'", guard)
    assert "stageResult: 'UNSTABLE'" in guard


@pytest.mark.parametrize("stage", list(PUBLISH_STAGES))
def test_jenkinsfile_publish_ignores_the_build_result(
    jenkinsfile_calls: dict[str, tuple[str, str]], stage: str,
) -> None:
    guard, _ = jenkinsfile_calls[stage]

    assert "currentResult" not in guard
    assert "currentBuild.result" not in guard
    assert "SUCCESS" not in guard
