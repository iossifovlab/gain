"""A Jenkinsfile logs in to a registry only with its own Docker config.

``docker login`` and ``docker logout`` write ``~/.docker/config.json`` of
the agent user, unless ``DOCKER_CONFIG`` names another directory. The
``docker logout`` of one build then removes the credentials of a
concurrent build on the same agent (gain#2434). The guard below reads
every ``Jenkinsfile*`` of the repo and fails when a ``docker login`` or
a ``docker logout`` in the script of an ``sh`` step has no
``export DOCKER_CONFIG=`` line before it in the same script
(gain#2436).

The CI images hold no root ``Jenkinsfile``: only a checkout runs the
guard on the tree.
"""
import functools
import pathlib
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass

import pytest

CORE = pathlib.Path(__file__).resolve().parents[1]
REPO_ROOT = CORE.parent
JENKINSFILE = REPO_ROOT / "Jenkinsfile"
GIT = shutil.which("git")

# A line continuation is ``\`` and a newline in the raw text, or ``\\``
# and a newline in a string literal that escapes the backslash.
LINE_CONTINUATION = re.compile(r"\\+\n")
DOCKER_AUTH_COMMAND = re.compile(r"\bdocker(?:\s|\\+\n)+log(?:in|out)\b")
EXPORT_DOCKER_CONFIG = re.compile(
    r"(?:^|;|&&)[ \t]*export[ \t]+DOCKER_CONFIG=", re.MULTILINE)
# A quoted shell word on one line: an export in it is text, not a command.
SHELL_QUOTED_WORD = re.compile(r"\"(?:\\.|[^\"\\\n])*\"|'[^'\n]*'")


@dataclass(frozen=True)
class Token:
    """One token of the Groovy text of a Jenkinsfile.

    ``kind`` is ``"id"``, ``"str"``, ``"nl"`` or ``"punct"``. A ``"str"``
    token holds the raw content of a string literal as ``value`` and the
    offset of that content in the file as ``offset``.
    """

    kind: str
    value: str
    offset: int

    def is_punct(self, chars: str) -> bool:
        """Tell if the token is one of the punctuation ``chars``."""
        return self.kind == "punct" and self.value in chars


# The four forms of a Groovy string literal, the triple-quoted ones first.
STRING_LITERAL = "|".join([
    r"'''(?:\\.|[^\\])*?'''",
    r'"""(?:\\.|[^\\])*?"""',
    r"'(?:\\.|[^'\\])*'",
    r'"(?:\\.|[^"\\])*"',
])
GROOVY_TOKEN = re.compile(
    r"(?P<comment>//[^\n]*|/\*.*?\*/)"
    rf"|(?P<str>{STRING_LITERAL})"
    r"|(?P<id>\w+)"
    r"|(?P<nl>\n)"
    r"|(?P<space>[^\S\n]+)"
    r"|(?P<punct>.)",
    re.DOTALL)


def groovy_tokens(text: str) -> list[Token]:
    """Split the Groovy text of a Jenkinsfile into tokens.

    The tokens leave out the ``//`` and the ``/* */`` comments. The
    tokenizer does not read slashy strings. A backslash in a string
    literal escapes the next character, a newline too.
    """
    tokens: list[Token] = []
    for match in GROOVY_TOKEN.finditer(text):
        kind = match.lastgroup
        assert kind is not None
        if kind in ("comment", "space"):
            continue
        if kind == "str":
            quote = 3 if match.group(0)[:3] in ("'''", '"""') else 1
            tokens.append(Token(
                kind, match.group(0)[quote:-quote], match.start() + quote))
        else:
            tokens.append(Token(kind, match.group(0), match.start()))
    return tokens


# A newline after one of these tokens continues the arguments of a
# ``sh`` step without parentheses.
CONTINUATION = ",+:"


def _step_arguments(tokens: list[Token], start: int) -> list[Token]:
    """Return the argument tokens of the step whose name is at ``start``."""
    i = start + 1
    if i < len(tokens) and tokens[i].is_punct("("):
        depth = 0
        for end in range(i, len(tokens)):
            if tokens[end].is_punct("([{"):
                depth += 1
            elif tokens[end].is_punct(")]}"):
                depth -= 1
            if depth == 0:
                return tokens[i + 1:end]
        return tokens[i + 1:]
    args: list[Token] = []
    for token in tokens[i:]:
        if token.kind == "nl":
            if args and args[-1].is_punct(CONTINUATION):
                continue
            break
        if token.is_punct("};"):
            break
        args.append(token)
    return args


def _script_tokens(args: list[Token]) -> list[Token]:
    """Return the string tokens of the script argument of a step.

    The script is the ``script:`` argument, or else the first
    positional argument.
    """
    arguments: list[list[Token]] = [[]]
    depth = 0
    for token in args:
        if token.kind == "nl":
            continue
        if token.is_punct("([{"):
            depth += 1
        elif token.is_punct(")]}"):
            depth -= 1
        if token.is_punct(",") and depth == 0:
            arguments.append([])
        else:
            arguments[-1].append(token)
    positional = None
    for argument in arguments:
        named = (
            len(argument) > 1 and argument[0].kind == "id"
            and argument[1].is_punct(":"))
        if named and argument[0].value == "script":
            positional = argument[2:]
            break
        if not named and positional is None:
            positional = argument
    return [token for token in positional or [] if token.kind == "str"]


@dataclass(frozen=True)
class Script:
    """The shell script of one ``sh`` step.

    ``offsets`` holds the offset in the file of each character of
    ``text``.
    """

    text: str
    offsets: list[int]


def sh_scripts(jenkinsfile: str) -> list[Script]:
    """Return the shell script of each ``sh`` step of a Jenkinsfile."""
    tokens = groovy_tokens(jenkinsfile)
    scripts: list[Script] = []
    for i, token in enumerate(tokens):
        if token.kind != "id" or token.value != "sh":
            continue
        parts = _script_tokens(_step_arguments(tokens, i))
        if not parts:
            continue
        scripts.append(Script(
            "".join(part.value for part in parts),
            [part.offset + k for part in parts
             for k in range(len(part.value))]))
    return scripts


@dataclass(frozen=True)
class DockerAuthCommand:
    """A ``docker login`` or ``docker logout`` in the script of a step.

    ``covered`` tells if an ``export DOCKER_CONFIG=`` line comes before
    the command in the same script.
    """

    path: str
    line: int
    command: str
    covered: bool

    def __str__(self) -> str:
        return f"{self.path}:{self.line}: {self.command}"


def _without_comment_lines(script: str) -> str:
    """Blank each line of ``script`` that is a shell comment.

    The blanked text keeps the offset of each character.
    """
    return "".join(
        re.sub(r"[^\n]", " ", line) if line.lstrip().startswith("#")
        else line
        for line in script.splitlines(keepends=True))


def docker_auth_commands(
    path: str, jenkinsfile: str,
) -> list[DockerAuthCommand]:
    """Return each ``docker login`` and ``docker logout`` of the scripts.

    A command in a ``trap`` string counts as a command of its script.
    The comment lines of a script do not count.
    """
    found: list[DockerAuthCommand] = []
    for script in sh_scripts(jenkinsfile):
        text = _without_comment_lines(script.text)
        export = EXPORT_DOCKER_CONFIG.search(SHELL_QUOTED_WORD.sub(
            lambda word: " " * len(word.group(0)), text))
        for match in DOCKER_AUTH_COMMAND.finditer(text):
            offset = script.offsets[match.start()]
            found.append(DockerAuthCommand(
                path,
                jenkinsfile.count("\n", 0, offset) + 1,
                " ".join(
                    LINE_CONTINUATION.sub(" ", match.group(0)).split()),
                export is not None and export.start() < match.start()))
    return found


def uncovered_docker_auth_commands(
    path: str, jenkinsfile: str,
) -> list[DockerAuthCommand]:
    """Return the commands with no ``export DOCKER_CONFIG=`` before them."""
    return [
        command for command in docker_auth_commands(path, jenkinsfile)
        if not command.covered]


def login_lines(jenkinsfile: str) -> list[tuple[int, bool]]:
    """Return the line and the cover of each command of the text."""
    return [
        (command.line, command.covered)
        for command in docker_auth_commands("Jenkinsfile", jenkinsfile)]


def test_login_without_an_export_fails() -> None:
    """A docker login with no export of DOCKER_CONFIG before it fails."""
    jenkinsfile = (
        "stage('push') {\n"
        "    sh '''\n"
        "        docker login -u x registry.example.org\n"
        "        docker push registry.example.org/x\n"
        "    '''\n"
        "}\n")

    failures = uncovered_docker_auth_commands("Jenkinsfile", jenkinsfile)

    assert [failure.line for failure in failures] == [3]


def jenkinsfile_paths(root: pathlib.Path) -> list[str]:
    """Return the path of each ``Jenkinsfile*`` of the git repo at ``root``.

    The paths are relative to ``root``. The list holds the tracked files
    and the untracked files that git does not ignore, so a new
    Jenkinsfile counts before ``git add``. An ignored copy, for example
    in a worktree under ``.claude/worktrees/``, is not a file of the
    repo.
    """
    listing = subprocess.run(
        [GIT or "git", "-C", str(root), "ls-files", "-z", "--cached",
         "--others", "--exclude-standard", "--",
         "Jenkinsfile*", "**/Jenkinsfile*"],
        check=True, capture_output=True, text=True).stdout
    return sorted(path for path in listing.split("\0") if path)


@functools.cache
def read_jenkinsfiles() -> dict[str, str]:
    """Map each ``Jenkinsfile*`` of the repo to its text.

    The keys are paths relative to the repo root. The whole guard skips
    when the root ``Jenkinsfile`` is not in the tree: the CI images
    hold only a part of the Jenkinsfiles.
    """
    if not JENKINSFILE.exists():
        pytest.skip(f"{JENKINSFILE} is not in this checkout")
    return {
        path: (REPO_ROOT / path).read_text()
        for path in jenkinsfile_paths(REPO_ROOT)}


@pytest.mark.skipif(GIT is None, reason="git is not on PATH")
def test_ignored_jenkinsfiles_are_not_read(tmp_path: pathlib.Path) -> None:
    """A Jenkinsfile that git ignores is not a file of the repo."""
    for path in ("Jenkinsfile", ".claude/worktrees/old/Jenkinsfile",
                 "web_e2e/Jenkinsfile.e2e"):
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text("sh 'echo'\n")
    (tmp_path / ".gitignore").write_text("/.claude/*\n")
    subprocess.run([GIT or "git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(
        [GIT or "git", "-C", str(tmp_path), "add",
         "Jenkinsfile", "web_e2e/Jenkinsfile.e2e"],
        check=True)

    paths = jenkinsfile_paths(tmp_path)

    assert paths == ["Jenkinsfile", "web_e2e/Jenkinsfile.e2e"]


@pytest.mark.skipif(GIT is None, reason="git is not on PATH")
def test_new_jenkinsfiles_are_read_before_git_add(
        tmp_path: pathlib.Path) -> None:
    """A Jenkinsfile that git does not track yet is a file of the repo."""
    for path in ("Jenkinsfile", "Jenkinsfile.foo"):
        (tmp_path / path).write_text("sh 'echo'\n")
    subprocess.run([GIT or "git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(
        [GIT or "git", "-C", str(tmp_path), "add", "Jenkinsfile"],
        check=True)

    paths = jenkinsfile_paths(tmp_path)

    assert paths == ["Jenkinsfile", "Jenkinsfile.foo"]


@pytest.mark.skipif(GIT is None, reason="git is not on PATH")
def test_tree_guard_skips_the_ignored_jenkinsfiles(
        tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The tree guard reads only the Jenkinsfiles that git lists."""
    for path in ("Jenkinsfile", ".claude/worktrees/old/Jenkinsfile"):
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text("sh 'echo'\n")
    (tmp_path / ".gitignore").write_text("/.claude/*\n")
    subprocess.run([GIT or "git", "init", "-q", str(tmp_path)], check=True)
    monkeypatch.setattr(sys.modules[__name__], "REPO_ROOT", tmp_path)
    monkeypatch.setattr(
        sys.modules[__name__], "JENKINSFILE", tmp_path / "Jenkinsfile")
    read_jenkinsfiles.cache_clear()

    try:
        paths = sorted(read_jenkinsfiles())
    finally:
        read_jenkinsfiles.cache_clear()

    assert paths == ["Jenkinsfile"]


def test_jenkinsfiles_use_a_docker_config_of_the_script() -> None:
    """Each docker login and logout follows an export of DOCKER_CONFIG."""
    failures = [
        str(command)
        for path, text in read_jenkinsfiles().items()
        for command in uncovered_docker_auth_commands(path, text)]

    assert failures == []


@pytest.mark.parametrize("path", [
    "Jenkinsfile",
    "Jenkinsfile.release",
    "web_e2e/Jenkinsfile.e2e",
])
def test_guard_checks_a_docker_login_of_the_jenkinsfile(path: str) -> None:
    """The guard finds a docker login in each Jenkinsfile that has one."""
    text = read_jenkinsfiles()[path]

    logins = [
        command for command in docker_auth_commands(path, text)
        if command.command == "docker login"]

    assert logins != []


def test_logout_without_an_export_fails() -> None:
    """A docker logout with no export of DOCKER_CONFIG before it fails."""
    jenkinsfile = (
        "sh '''\n"
        "    docker pull registry.example.org/x\n"
        "    docker logout registry.example.org\n"
        "'''\n")

    failures = uncovered_docker_auth_commands("Jenkinsfile", jenkinsfile)

    assert [(f.line, f.command) for f in failures] == [
        (3, "docker logout")]


def test_export_in_another_script_does_not_cover_a_login() -> None:
    """The export of one sh script does not cover the next script."""
    jenkinsfile = (
        "sh '''\n"
        '    export DOCKER_CONFIG="$WORKSPACE/.docker-cfg"\n'
        "'''\n"
        "sh '''\n"
        "    docker login -u x registry.example.org\n"
        "'''\n")

    failures = uncovered_docker_auth_commands("Jenkinsfile", jenkinsfile)

    assert [failure.line for failure in failures] == [5]


def test_export_then_login_then_trap_logout_passes() -> None:
    """A script that exports DOCKER_CONFIG first passes, its trap too."""
    jenkinsfile = (
        "sh '''\n"
        '    export DOCKER_CONFIG="$WORKSPACE/.docker-cfg-$BUILD_NUMBER"\n'
        "    docker login -u x registry.example.org\n"
        "    trap 'docker logout registry.example.org' EXIT\n"
        "'''\n")

    commands = docker_auth_commands("Jenkinsfile", jenkinsfile)

    assert [(c.line, c.command, c.covered) for c in commands] == [
        (3, "docker login", True),
        (4, "docker logout", True)]


def test_export_after_the_login_does_not_cover_it() -> None:
    """An export of DOCKER_CONFIG after the docker login does not cover it."""
    jenkinsfile = (
        "sh '''\n"
        "    docker login -u x registry.example.org\n"
        '    export DOCKER_CONFIG="$WORKSPACE/.docker-cfg"\n'
        "'''\n")

    failures = uncovered_docker_auth_commands("Jenkinsfile", jenkinsfile)

    assert [failure.line for failure in failures] == [2]


def test_escaped_quote_does_not_end_the_script() -> None:
    """A \\' in a one-line script does not end the script."""
    jenkinsfile = (
        "sh 'echo it\\'s && docker login -u x registry.example.org'\n")

    assert login_lines(jenkinsfile) == [(1, False)]


def test_shell_comment_line_with_a_login_does_not_count() -> None:
    """A # comment line of a script holds no docker login."""
    jenkinsfile = (
        "sh '''\n"
        "    # The docker login below uses the config of the script.\n"
        "    echo done\n"
        "'''\n")

    assert docker_auth_commands("Jenkinsfile", jenkinsfile) == []


def test_groovy_comment_line_with_a_login_does_not_count() -> None:
    """A // comment line of the Groovy text holds no docker login."""
    jenkinsfile = (
        "sh(\n"
        "    // Run 'docker login -u x' only with the config of the script.\n"
        "    script: 'echo done',\n"
        ")\n")

    assert docker_auth_commands("Jenkinsfile", jenkinsfile) == []


def test_triple_double_quoted_script_with_escaped_dollars_is_read() -> None:
    """A script in triple double quotes with an escaped $ is read."""
    jenkinsfile = (
        'sh """\n'
        '    export DOCKER_CONFIG="\\$WORKSPACE/.docker-cfg-${tag}"\n'
        "    docker login -u x registry.example.org\n"
        '"""\n')

    assert login_lines(jenkinsfile) == [(3, True)]


def test_script_argument_in_parentheses_is_read() -> None:
    """The script: argument of an sh(...) call is read."""
    jenkinsfile = (
        "int code = sh(\n"
        "    returnStatus: true,\n"
        "    script: '''\n"
        "        docker login -u x registry.example.org\n"
        "    ''',\n"
        ")\n")

    assert login_lines(jenkinsfile) == [(4, False)]


@pytest.mark.parametrize("jenkinsfile", [
    "def x = sh(script: 'docker login r', returnStdout: true)\n",
    "X = sh(script: 'docker login r', returnStdout: true)\n",
    ("String out = sh(script: '''\n"
     "docker login r\n"
     "''')\n"),
    "if (sh(script: 'docker login r', returnStatus: true) != 0) {}\n",
])
def test_sh_step_in_an_expression_is_read(jenkinsfile: str) -> None:
    """An sh(...) step whose result a statement uses is read."""
    assert [line for line, _ in login_lines(jenkinsfile)] != []


@pytest.mark.parametrize("export_line", [
    "    set -e; export DOCKER_CONFIG=/a\n",
    "    true && export DOCKER_CONFIG=/b\n",
])
def test_export_after_a_separator_covers_a_later_login(
    export_line: str,
) -> None:
    """An export of DOCKER_CONFIG after ; or && on a line counts."""
    jenkinsfile = (
        "sh '''\n"
        f"{export_line}"
        "    docker login -u x registry.example.org\n"
        "'''\n")

    assert login_lines(jenkinsfile) == [(3, True)]


def test_export_after_a_separator_in_an_echo_does_not_count() -> None:
    """A quoted '; export DOCKER_CONFIG=' does not cover a login."""
    jenkinsfile = (
        "sh '''\n"
        '    echo "run: true; export DOCKER_CONFIG=/tmp/x"\n'
        "    docker login -u x registry.example.org\n"
        "'''\n")

    assert login_lines(jenkinsfile) == [(3, False)]


def test_login_before_an_export_on_the_same_line_fails() -> None:
    """A docker login before an export on the same line is not covered."""
    jenkinsfile = (
        "sh 'docker login -u x r && export DOCKER_CONFIG=/a'\n")

    assert login_lines(jenkinsfile) == [(1, False)]


def test_export_in_an_echo_does_not_cover_a_login() -> None:
    """Text that only mentions an export of DOCKER_CONFIG does not count."""
    jenkinsfile = (
        "sh '''\n"
        '    echo "run: export DOCKER_CONFIG=/tmp/x"\n'
        "    docker login -u x registry.example.org\n"
        "'''\n")

    assert login_lines(jenkinsfile) == [(3, False)]


def test_quote_in_a_block_comment_does_not_hide_a_login() -> None:
    """An unbalanced quote in a /* */ comment does not hide a login."""
    jenkinsfile = (
        "/* it's */\n"
        "sh '''\n"
        "    docker login -u x registry.example.org\n"
        "'''\n")

    assert login_lines(jenkinsfile) == [(3, False)]


def test_quote_in_a_multi_line_block_comment_does_not_hide_a_login() -> None:
    """A quote on an inner line of a /* */ comment hides no login."""
    jenkinsfile = (
        "/*\n"
        " * it's a header\n"
        " */\n"
        "sh '''\n"
        "    docker login -u x registry.example.org\n"
        "'''\n")

    assert login_lines(jenkinsfile) == [(5, False)]


def test_sh_step_in_a_block_comment_does_not_count() -> None:
    """An sh step inside a /* */ comment holds no docker login."""
    jenkinsfile = (
        "/*\n"
        "sh 'docker login -u x registry.example.org'\n"
        "*/\n")

    assert login_lines(jenkinsfile) == []


def test_script_argument_after_a_label_is_read() -> None:
    """The script: argument on the line after a label: argument is read."""
    jenkinsfile = (
        'sh label: "Log in to ${registry}",\n'
        '    script: """\n'
        "        docker login -u x ${registry}\n"
        '    """\n')

    assert login_lines(jenkinsfile) == [(3, False)]


def test_one_line_script_is_read() -> None:
    """A one-line sh '...' step is read."""
    jenkinsfile = "sh 'docker login -u x registry.example.org'\n"

    assert login_lines(jenkinsfile) == [(1, False)]


def test_one_line_script_continued_with_a_backslash_is_read() -> None:
    """An sh '...' step that continues over lines with \\ is read."""
    jenkinsfile = (
        "sh 'echo start && \\\n"
        "    docker login -u x registry.example.org'\n")

    assert login_lines(jenkinsfile) == [(2, False)]


def test_login_split_by_an_escaped_continuation_is_read() -> None:
    """A docker login split over lines with an escaped \\ is read."""
    jenkinsfile = "sh '''\n docker \\\\\n login -u x r\n'''\n"

    assert login_lines(jenkinsfile) == [(2, False)]


def test_semicolon_ends_an_sh_step_without_parentheses() -> None:
    """A ; ends an sh step, so the next step is its own script."""
    jenkinsfile = (
        "sh 'x'; sh 'export DOCKER_CONFIG=/a && docker login r'\n")

    assert login_lines(jenkinsfile) == [(1, True)]


def test_script_joined_with_plus_is_read() -> None:
    """A script: value that joins strings with + is read as one script."""
    jenkinsfile = (
        "sh(\n"
        "    script: 'export DOCKER_CONFIG=\"$WORKSPACE/.cfg\" && ' +\n"
        "            'docker login -u x registry.example.org',\n"
        "    returnStatus: true)\n")

    assert login_lines(jenkinsfile) == [(3, True)]


def test_failure_names_the_file_and_the_line() -> None:
    """The failure message names the file and the line of the command."""
    jenkinsfile = (
        "sh '''\n"
        "    docker login -u x registry.example.org\n"
        "'''\n")

    failures = uncovered_docker_auth_commands(
        "web_e2e/Jenkinsfile.e2e", jenkinsfile)

    assert [str(failure) for failure in failures] == [
        "web_e2e/Jenkinsfile.e2e:2: docker login"]


def test_string_literals_are_not_punctuation() -> None:
    """An empty string or a ',' string does not end or split a step."""
    jenkinsfile = (
        "sh(script: '' + 'echo a', label: ',', returnStatus: true)\n"
        "sh 'echo b'\n")

    scripts = [script.text for script in sh_scripts(jenkinsfile)]

    assert scripts == ["echo a", "echo b"]
