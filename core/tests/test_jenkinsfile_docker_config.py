"""A Jenkinsfile script logs in to a registry only with its own config.

``docker login`` and ``docker logout`` write the ``~/.docker/config.json``
of the agent user, unless ``DOCKER_CONFIG`` names another directory. On a
shared agent, the ``docker logout`` of one build then removes the
credentials of a concurrent build (gain#2434). Each ``sh`` script of a
Jenkinsfile that runs one of the two commands must first run
``export DOCKER_CONFIG=`` in the same script. A ``DOCKER_CONFIG`` of a
stage ``environment`` block or of ``withEnv`` does not count, because the
root ``Jenkinsfile`` scopes the variable to the script on purpose.

The guard reads each ``Jenkinsfile*`` of the checkout as text. The CI
images hold no root ``Jenkinsfile``: only a checkout runs the guard.
"""
import os
import pathlib
import re
from typing import NamedTuple

import pytest

CORE = pathlib.Path(__file__).resolve().parents[1]
REPO_ROOT = CORE.parent
ROOT_JENKINSFILE = REPO_ROOT / "Jenkinsfile"

# The directories that hold no Jenkinsfile of the repo.
SKIPPED_DIRS = {
    "node_modules", "__pycache__", "target", "dist", ".git", ".venv",
}

DOCKER_AUTH = re.compile(r"\bdocker\s+(?:login|logout)\b")
EXPORT_DOCKER_CONFIG = re.compile(r"\bexport\s+DOCKER_CONFIG=")
SH_STEP = re.compile(r"(?m)(?:^|[{;])[ \t]*sh(?=[\s(])")
NAMED_ARG = re.compile(r"\s*(?:\w+\s*:\s*)?")
QUOTES = ("'''", '"""', "'", '"')
ESCAPES = {"n": "\n", "t": "\t"}


class Failure(NamedTuple):
    """A ``docker login`` or ``docker logout`` with no own config."""

    path: str
    line: int
    command: str

    def __str__(self) -> str:
        return f"{self.path}:{self.line}: {self.command}"


# A decoded character and its offset in the Jenkinsfile.
Chars = list[tuple[str, int]]


def read_literal(text: str, pos: int) -> tuple[Chars, int] | None:
    """Read the Groovy string literal that starts at ``pos``.

    Return the decoded characters and the position after the literal,
    or ``None`` when no literal starts at ``pos``. The decoding turns
    ``\\n`` into a newline, drops ``\\`` before a newline, and drops the
    ``\\`` of any other escape, such as ``\\$``.
    """
    quote = next((q for q in QUOTES if text.startswith(q, pos)), None)
    if quote is None:
        return None
    chars: Chars = []
    i = pos + len(quote)
    while i < len(text) and not text.startswith(quote, i):
        if text[i] != "\\" or i + 1 >= len(text):
            chars.append((text[i], i))
            i += 1
            continue
        nxt = text[i + 1]
        if nxt != "\n":
            chars.append((ESCAPES.get(nxt, nxt), i))
        i += 2
    return chars, i + len(quote)


def read_value(text: str, pos: int) -> tuple[Chars, int]:
    """Read one argument value: string literals joined with ``+``."""
    chars: Chars = []
    while True:
        literal = read_literal(text, pos)
        if literal is None:
            # A bare word, such as ``true``, or a variable.
            word = re.compile(r"[\w.$]+").match(text, pos)
            return chars, word.end() if word else pos
        chars += literal[0]
        pos = literal[1]
        plus = re.compile(r"\s*\+\s*").match(text, pos)
        if plus is None:
            return chars, pos
        pos = plus.end()


def sh_scripts(text: str) -> list[Chars]:
    """Return the decoded script of each ``sh`` step of ``text``.

    A step can hold the script, and the named arguments, in the forms
    ``sh '...'``, ``sh(script: ...)`` and ``sh label: ..., script: ...``.
    The label and the other arguments are not scripts: the function
    keeps only the first argument and the ``script:`` argument.
    """
    scripts: list[Chars] = []
    pos = 0
    while (step := SH_STEP.search(text, pos)) is not None:
        pos = step.end()
        paren = re.compile(r"\s*\(").match(text, pos)
        if paren:
            pos = paren.end()
        first = True
        while True:
            arg = NAMED_ARG.match(text, pos)
            assert arg is not None
            name = arg.group(0).strip().rstrip(":").strip()
            chars, end = read_value(text, arg.end())
            if end == arg.end():
                break
            if chars and ((first and not name) or name == "script"):
                scripts.append(chars)
            first = False
            pos = end
            comma = re.compile(r"\s*,").match(text, pos)
            if comma is None:
                break
            pos = comma.end()
    return scripts


def script_lines(chars: Chars) -> list[tuple[int, str]]:
    """Split a decoded script into lines.

    Each line comes with the offset of its first character.
    """
    lines: list[tuple[int, str]] = []
    start = 0
    for i, (char, _) in enumerate([*chars, ("\n", 0)]):
        if char == "\n":
            part = chars[start:i]
            if part:
                lines.append((part[0][1], "".join(c for c, _ in part)))
            start = i + 1
    return lines


class AuthCommand(NamedTuple):
    """A ``docker login`` or ``docker logout`` of one ``sh`` script."""

    line: int
    command: str
    has_own_config: bool


def auth_commands(text: str) -> list[AuthCommand]:
    """Return each ``docker login`` and ``docker logout`` of ``text``.

    The function reads only the shell scripts of the ``sh`` steps, and
    skips the comment lines that start with ``#`` or ``//``. A command in
    a ``trap`` string counts as a command of its script.
    """
    found: list[AuthCommand] = []
    for script in sh_scripts(text):
        exported = False
        for offset, line in script_lines(script):
            if line.lstrip().startswith(("#", "//")):
                continue
            export = EXPORT_DOCKER_CONFIG.search(line)
            for command in DOCKER_AUTH.finditer(line):
                covered = exported or (
                    export is not None and export.start() < command.start())
                found.append(AuthCommand(
                    text.count("\n", 0, offset) + 1,
                    line.strip(), covered))
            exported = exported or export is not None
    return found


def shared_config_commands(path: str, text: str) -> list[Failure]:
    """Return the commands of ``text`` that use the shared config.

    A command fails when no ``export DOCKER_CONFIG=`` of its own
    ``sh`` script comes before it.
    """
    return [
        Failure(path, command.line, command.command)
        for command in auth_commands(text)
        if not command.has_own_config]


def jenkinsfiles() -> dict[str, str]:
    """Map each ``Jenkinsfile*`` of the checkout to its text.

    The keys are paths relative to the repo root.
    """
    if not ROOT_JENKINSFILE.exists():
        # The CI images have no root Jenkinsfile: only a checkout runs
        # the guard, on all the files or on none.
        pytest.skip(f"{ROOT_JENKINSFILE} is not in this checkout")
    found: dict[str, str] = {}
    for dirpath, dirnames, filenames in os.walk(REPO_ROOT):
        dirnames[:] = [d for d in dirnames if d not in SKIPPED_DIRS]
        for name in filenames:
            if name.startswith("Jenkinsfile"):
                path = pathlib.Path(dirpath, name)
                found[path.relative_to(REPO_ROOT).as_posix()] = \
                    path.read_text()
    return found


def test_jenkinsfiles_use_an_own_docker_config() -> None:
    """No Jenkinsfile script logs in or out with the shared config."""
    failures = [
        failure
        for path, text in jenkinsfiles().items()
        for failure in shared_config_commands(path, text)]

    assert not failures, (
        "docker login or docker logout without an `export DOCKER_CONFIG=` "
        "earlier in the same sh script:\n"
        + "\n".join(f"  {failure}" for failure in failures))


@pytest.mark.parametrize("path", [
    "Jenkinsfile",
    "Jenkinsfile.release",
    "web_e2e/Jenkinsfile.e2e",
])
def test_guard_checks_a_docker_login_in(path: str) -> None:
    """The guard reads at least one docker login of the file."""
    commands = auth_commands(jenkinsfiles()[path])

    assert any("docker login" in c.command for c in commands)


def test_login_without_export_fails() -> None:
    text = "sh '''\n  docker login registry\n'''\n"

    failures = shared_config_commands("J", text)

    assert [f.line for f in failures] == [2]


def test_logout_without_export_fails() -> None:
    text = "sh '''\n  docker logout registry\n'''\n"

    failures = shared_config_commands("J", text)

    assert [f.line for f in failures] == [2]


def test_export_of_another_script_does_not_cover_a_login() -> None:
    text = (
        "sh '''\n  export DOCKER_CONFIG=/a\n'''\n"
        "sh '''\n  docker login registry\n'''\n")

    failures = shared_config_commands("J", text)

    assert [f.line for f in failures] == [5]


def test_export_then_login_then_trap_logout_passes() -> None:
    text = (
        "sh '''\n"
        '  export DOCKER_CONFIG="$WORKSPACE/.cfg"\n'
        "  docker login registry\n"
        "  trap 'docker logout registry || true' EXIT\n"
        "'''\n")

    assert shared_config_commands("J", text) == []


def test_trap_logout_before_the_export_line_fails() -> None:
    text = (
        "sh '''\n"
        "  trap 'docker logout r' EXIT\n"
        "  export DOCKER_CONFIG=/a\n"
        "'''\n")

    assert len(shared_config_commands("J", text)) == 1


def test_hash_and_slash_comment_lines_do_not_count() -> None:
    text = (
        "// docker login in a Groovy comment\n"
        "sh '''\n"
        "  # docker login in a shell comment\n"
        "  // docker logout in a comment line of the script\n"
        "  true\n"
        "'''\n")

    assert auth_commands(text) == []


@pytest.mark.parametrize("text", [
    "sh '''\n  docker login r\n'''",
    'sh """\n  docker login r\n"""',
    "sh(script: '''\n  docker login r\n''', returnStdout: true)",
    "sh label: 'login', script: '''\n  docker login r\n'''",
    "sh 'docker login r'",
    "sh 'true && \\\n  docker login r'",
    "sh(script: 'true\\n' +\n  'docker login r')",
], ids=[
    "triple-single", "triple-double", "paren-script", "label-script",
    "one-line", "backslash-continued", "plus-joined",
])
def test_every_sh_form_is_read(text: str) -> None:
    failures = shared_config_commands("J", text)

    assert len(failures) == 1


def test_dollar_escape_of_a_triple_double_script_is_read() -> None:
    text = (
        'sh """\n'
        '  export DOCKER_CONFIG="\\$WORKSPACE/.cfg"\n'
        '  docker login r\n'
        '"""\n')

    assert shared_config_commands("J", text) == []


def test_the_label_of_an_sh_step_is_not_a_script() -> None:
    text = "sh label: 'docker login', script: 'true'\n"

    assert auth_commands(text) == []


def test_failure_message_names_the_file_and_the_line() -> None:
    text = "pipeline {\n}\nsh '''\n  docker login r\n'''\n"

    failures = shared_config_commands("web_e2e/Jenkinsfile.e2e", text)

    assert [str(f) for f in failures] == [
        "web_e2e/Jenkinsfile.e2e:4: docker login r"]
