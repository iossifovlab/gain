"""Check and render the release notes of a gain release.

Usage::

    python3 release_notes.py check <tag> [--changes PATH]
    python3 release_notes.py markdown <tag> [--changes PATH]
    python3 release_notes.py publish <tag> --dry-run [--changes PATH]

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
and the action to stderr, and calls no network. ``publish`` without
``--dry-run`` exits 2: #2367 adds the call to the GitHub API.
"""
import argparse
import pathlib
import re
import sys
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
    starts = [
        index for index, line in enumerate(lines)
        if (match := _SECTION.match(line)) and match.group(1) == tag]
    if not starts:
        raise ReleaseNotesError(f"release notes: no section for tag {tag}")
    body: list[str] = []
    for line in lines[starts[0] + 1:]:
        if _SECTION.match(line):
            break
        body.append(line)
    return body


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
    if args.command == "publish" and not args.dry_run:
        print("release notes: publish without --dry-run is not "
              "implemented yet: #2367 adds the real publish",
              file=sys.stderr)
        return 2
    try:
        body = to_markdown(
            args.changes.read_text(encoding="utf-8"), args.tag)
    except ReleaseNotesError as error:
        print(error, file=sys.stderr)
        return 1
    if args.command == "publish":
        # stdout carries the body alone: the Jenkins stage writes it
        # to release-notes.md. The action goes to stderr.
        print(f"release notes: dry run: would create the GitHub "
              f"release {args.tag} of iossifovlab/gain with this body",
              file=sys.stderr)
    print(body, end="")
    return 0


if __name__ == "__main__":
    sys.exit(main())
