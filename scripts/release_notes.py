"""Check and render the release notes of a gain release.

Usage::

    python3 release_notes.py check <tag> [--changes PATH]
    python3 release_notes.py markdown <tag> [--changes PATH]
    python3 release_notes.py publish <tag> [--dry-run] [--changes PATH]

The ``Pre-flight: release notes`` and ``Publish GitHub release`` stages
of ``Jenkinsfile.release`` run the script on a ``builder`` agent,
outside of a CI image, so the script uses the Python standard library
only.

A section of ``--changes`` (default ``docs/source/changes.rst``) starts
at a column-0 ``* `` heading. ``check`` exits 0 when the first heading
is the tag. Otherwise the check prints one line that names the tag and
the first section, and exits 1.

``markdown`` prints the section of the tag as GitHub Markdown, by
``to_markdown``. ``publish --dry-run`` prints the same body to stdout
and the action to stderr, and calls no network.

``publish`` without ``--dry-run`` creates the GitHub release of the
tag in iossifovlab/gain, or updates it when it exists, with the body.
It reads the token from ``GH_TOKEN``, and exits 2 with no call when
``GH_TOKEN`` is unset or empty. It prints the body alone to stdout and
the action and the release URL to stderr. Any answer of the GitHub API
that the publish cannot use exits 1.
"""
import argparse
import itertools
import json
import os
import pathlib
import re
import sys
import urllib.error
import urllib.request
from collections.abc import Sequence

DEFAULT_CHANGES = "docs/source/changes.rst"

# A section heading starts at column 0. The items under a section are
# indented, so a nested ``* `` bullet never matches. The first heading
# is the section, also when its text is not a bare version: a heading
# such as ``* 2026.12.0 (draft)`` then fails the check.
_SECTION = re.compile(r"^\* (.*\S)\s*$")


def first_section(text: str) -> str | None:
    """Return the text of the first section heading, or None."""
    for line in text.splitlines():
        match = _SECTION.match(line)
        if match:
            return match.group(1)
    return None


class ReleaseNotesError(ValueError):
    """The release notes have no section for a tag, or bad markup."""


_BULLET = re.compile(r"^( *)\* (.*)$")
# The literal comes first in the alternation, so a link or a role
# inside a literal stays a literal.
_INLINE = re.compile(
    r"``(?P<literal>.+?)``"
    r"|:(?P<role>[\w.+-]+):`(?P<target>[^`]*)`"
    r"|`(?P<text>[^`<]*?)\s*<(?P<url>[^>]*)>`__?")
ISSUES_URL = "https://github.com/iossifovlab/gain/issues"


def section_lines(text: str, tag: str) -> list[str]:
    """Return the lines of the section of ``tag``, less its heading."""
    lines = text.splitlines()
    start = next(
        (index for index, line in enumerate(lines)
         if (match := _SECTION.match(line)) and match.group(1) == tag),
        None)
    if start is None:
        raise ReleaseNotesError(f"release notes: no section for tag {tag}")
    return list(itertools.takewhile(
        lambda line: not _SECTION.match(line), lines[start + 1:]))


def _inline(text: str) -> str:
    def replace(match: re.Match[str]) -> str:
        if match.group("literal") is not None:
            return f"`{match.group('literal')}`"
        if match.group("role") is not None:
            role, target = match.group("role"), match.group("target")
            if role != "issue":
                raise ReleaseNotesError(
                    f"release notes: the role :{role}: has no Markdown "
                    f"form, in: {text}")
            return f"[#{target}]({ISSUES_URL}/{target})"
        url = re.sub(r"\s+", "", match.group("url"))
        return f"[{match.group('text')}]({url})"
    return _INLINE.sub(replace, text)


def to_markdown(text: str, tag: str) -> str:
    """Return the section of ``tag`` in ``text`` as GitHub Markdown.

    The heading line goes. Each ``* `` bullet becomes a ``- `` bullet
    on one line, nested by its indent. A double-backtick literal
    becomes a code span. A ``` `text <url>`__ ``` link becomes a
    Markdown link with no whitespace in the URL. An ``:issue:`N```
    role becomes a link to issue N of iossifovlab/gain. Any other role
    raises ``ReleaseNotesError``, and so does a missing section. Text
    before the first bullet becomes one paragraph above the bullets.
    """
    intro: list[str] = []
    items: list[tuple[int, str]] = []
    for line in section_lines(text, tag):
        match = _BULLET.match(line)
        if match:
            items.append((len(match.group(1)), match.group(2).strip()))
        elif line.strip() and items:
            indent, item = items[-1]
            items[-1] = (indent, f"{item} {line.strip()}")
        elif line.strip():
            intro.append(line.strip())
    out: list[str] = []
    if intro:
        out.append(_inline(" ".join(intro)))
        if items:
            out.append("")
    indents: list[int] = []
    for indent, item in items:
        while indents and indents[-1] > indent:
            indents.pop()
        if not indents or indents[-1] < indent:
            indents.append(indent)
        level = len(indents) - 1
        out.append(f"{'  ' * level}- {_inline(item)}")
    return "\n".join(out) + "\n"


def check(tag: str, changes: pathlib.Path) -> int:
    """Exit 0 when the first section of ``changes`` is ``tag``."""
    first = first_section(changes.read_text(encoding="utf-8"))
    if first == tag:
        return 0
    if first is None:
        print(f"release notes: {changes} has no section, "
              f"so tag {tag} has no notes")
    else:
        print(f"release notes: the first section of {changes} is "
              f"{first}, not the tag {tag}")
    return 1


API_URL = "https://api.github.com/repos/iossifovlab/gain"


def github_request(
    method: str, url: str, token: str,
    payload: dict[str, str] | None = None,
) -> tuple[int, dict[str, object]]:
    """Send one call to the GitHub API, return the status and the JSON.

    An answer of 400 or more returns its status, as any other answer
    does. A network failure, or a body that is not JSON, raises
    ``GitHubError``.
    """
    # The URL is always an https URL of API_URL.
    request = urllib.request.Request(  # ruff: ignore[suspicious-url-open-usage]
        url, method=method,
        data=None if payload is None else json.dumps(payload).encode(),
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
        })
    try:
        with urllib.request.urlopen(  # ruff: ignore[suspicious-url-open-usage]
                request, timeout=60) as response:
            data = response.read()
            return response.status, json.loads(data) if data else {}
    except urllib.error.HTTPError as error:
        return error.code, {}
    except (urllib.error.URLError, TimeoutError) as error:
        raise GitHubError(
            f"release notes: {method} {url} failed: {error}") from error
    except json.JSONDecodeError as error:
        raise GitHubError(
            f"release notes: {method} {url} answered a body that is "
            f"not JSON") from error


class GitHubError(RuntimeError):
    """The GitHub API gave an answer that the publish cannot use."""


def _expect(
    method: str, url: str, token: str, expected: Sequence[int],
    payload: dict[str, str] | None = None,
) -> tuple[int, dict[str, object]]:
    status, data = github_request(method, url, token, payload)
    if status in (401, 403):
        raise GitHubError(
            f"release notes: GitHub rejects the token in GH_TOKEN: "
            f"{method} {url} got HTTP {status}")
    if status not in expected:
        raise GitHubError(
            f"release notes: {method} {url} got HTTP {status}")
    return status, data


def _release_id(tag: str, release: dict[str, object]) -> object:
    if "id" not in release:
        raise GitHubError(
            f"release notes: the GitHub release {tag} has no id")
    return release["id"]


def publish(tag: str, body: str, token: str) -> int:
    """Create or update the GitHub release of ``tag`` with ``body``.

    A GET of the release by tag decides: a 200 updates that release
    with a PATCH, a 404 creates it with a POST. The action and the
    release URL go to stderr. Return 0 on success, 1 on any other
    answer of the GitHub API.
    """
    try:
        status, release = _expect(
            "GET", f"{API_URL}/releases/tags/{tag}", token, (200, 404))
        if status == 200:
            action = "updated"
            _, release = _expect(
                "PATCH", f"{API_URL}/releases/{_release_id(tag, release)}",
                token, (200,), {"body": body})
        else:
            action = "created"
            _, release = _expect(
                "POST", f"{API_URL}/releases", token, (200, 201),
                {"tag_name": tag, "name": tag, "body": body})
    except GitHubError as error:
        print(error, file=sys.stderr)
        return 1
    print(f"release notes: {action} the GitHub release {tag}: "
          f"{release.get('html_url')}", file=sys.stderr)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """Run the subcommand that ``argv`` names."""
    parser = argparse.ArgumentParser(prog="release_notes.py")
    subcommands = parser.add_subparsers(dest="command", required=True)
    check_parser = subcommands.add_parser(
        "check", help="the tag is the first section of the release notes")
    markdown_parser = subcommands.add_parser(
        "markdown", help="print the section of the tag as GitHub Markdown")
    publish_parser = subcommands.add_parser(
        "publish", help="publish the GitHub release of the tag")
    publish_parser.add_argument(
        "--dry-run", action="store_true",
        help="print the body and the action, call no network")
    for subparser in (check_parser, markdown_parser, publish_parser):
        subparser.add_argument("tag")
        subparser.add_argument(
            "--changes", type=pathlib.Path,
            default=pathlib.Path(DEFAULT_CHANGES))
    args = parser.parse_args(argv)
    if args.command == "check":
        return check(args.tag, args.changes)
    publishes = args.command == "publish" and not args.dry_run
    token = os.environ.get("GH_TOKEN", "")
    if publishes and not token:
        print("release notes: GH_TOKEN is not set: publish reads the "
              "GitHub token from GH_TOKEN", file=sys.stderr)
        return 2
    try:
        body = to_markdown(
            args.changes.read_text(encoding="utf-8"), args.tag)
    except ReleaseNotesError as error:
        print(error, file=sys.stderr)
        return 1
    if publishes:
        code = publish(args.tag, body, token)
        if code != 0:
            return code
    elif args.command == "publish":
        # stdout carries the body alone: the Jenkins stage writes it
        # to release-notes.md. The action goes to stderr.
        print(f"release notes: dry run: would create the GitHub "
              f"release {args.tag} of iossifovlab/gain with this body",
              file=sys.stderr)
    print(body, end="")
    return 0


if __name__ == "__main__":
    sys.exit(main())
