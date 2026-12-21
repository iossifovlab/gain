"""Summarize the distinct errors of a Bombadil trace.

Usage::

    python3 bombadil_summary.py <trace.jsonl> <summary.txt>
        [--known-errors <file>] [--build-url <url>]

The ``Explore`` stage of ``web_e2e/Jenkinsfile.e2e`` runs the script on
a ``builder`` agent, outside of a CI image, so the script uses the
Python standard library only. The input is the output of
``bombadil trace --json``: one JSON object for each state, with the
metadata of the state under the key ``metadata``. The script skips a
record without that key, for example the error record at the end of
the trace.

The summary has one line for each distinct key, with four fields
separated by tabs:

1. ``known`` when the regular expression of one entry of the
   known-errors file matches the whole key, otherwise ``new``.
2. The key.
3. The count of states that have the key.
4. The action before the first state that has the key, as compact JSON.

The key of a console error is the first line of its message, which
Bombadil joins from the arguments of the call with spaces. The key of
an uncaught exception or of an unhandled rejection is the first line
of its message. The key of a server error of ``noServerErrors`` is
``noServerErrors``, the status and the path of the URL, separated by
single spaces, for example ``noServerErrors 500 /api/x``. The key has
no scheme, no host, no port, no query and no fragment, and an empty
path is ``/``. A server error is a snapshot entry with a three-digit
status, one space and an absolute URL with a scheme and a host. The
key of a violation of any other property is the name of the property.
A violation of a default error property or of ``noServerErrors`` with
no error in its snapshots also gets the name of the property as its
key.

An entry of the known-errors file (``scripts/bombadil_known_errors.txt``)
is the issue that tracks the error, ``#<n>`` or ``<org>/<repo>#<n>``,
one tab, and a regular expression: the rest of the line. An empty line
and a line that starts with ``# `` are comments. With no known-errors
file, each key is ``new``. With a malformed known-errors file, the
script prints the error, marks each key ``new``, names the error in
the message and exits with 1.

When one or more lines are ``new``, or the known-errors file does not
parse, the script also writes ``exploration-new.md`` next to the
summary: the text of the Zulip message, with each ``new`` line and the
build URL. Otherwise the script writes no such file and removes an old
one.
"""
import argparse
import json
import pathlib
import re
import sys
import urllib.parse
from collections.abc import Iterable, Iterator
from typing import Any, NamedTuple

NEW_MESSAGE = "exploration-new.md"

# The violation of each of these default properties of Bombadil repeats
# the errors that it found. The errors are the keys, so the property
# itself gets no line.
CONSOLE_ERRORS = "noConsoleErrors"
UNCAUGHT_EXCEPTIONS = "noUncaughtExceptions"
UNHANDLED_REJECTIONS = "noUnhandledPromiseRejections"

# The cell ``serverErrors`` of ``web_e2e/bombadil/gain.ts`` gives each
# 5xx response as its status, one space and its absolute URL.
SERVER_ERRORS = "noServerErrors"
SERVER_ERROR = re.compile(r"(?P<status>[0-9]{3}) (?P<url>\S+)")

# Bombadil formats an uncaught exception as text that starts with
# "Uncaught", and an unhandled rejection as text that starts with this.
REJECTION = "Uncaught (in promise)"

# The issue of an entry of the known-errors file.
ISSUE = re.compile(r"(?:[\w.-]+/[\w.-]+)?#\d+")


def _snapshot_values(violation: Any) -> Iterator[Any]:
    """Yield the value of each cell snapshot in a violation tree."""
    if isinstance(violation, dict):
        for key, value in violation.items():
            if key in ("snapshots", "antecedent_snapshots") \
                    and isinstance(value, list):
                for snapshot in value:
                    if isinstance(snapshot, dict) and "value" in snapshot:
                        yield snapshot["value"]
            else:
                yield from _snapshot_values(value)
    elif isinstance(violation, list):
        for item in violation:
            yield from _snapshot_values(item)


def _snapshot_entries(violation: Any) -> Iterator[Any]:
    """Yield each entry of the snapshot values that are lists."""
    for value in _snapshot_values(violation):
        if isinstance(value, list):
            yield from value


def _console_keys(violation: Any) -> Iterator[str]:
    for entry in _snapshot_entries(violation):
        if isinstance(entry, dict) and entry.get("level") == "error" \
                and isinstance(entry.get("message"), str):
            yield entry["message"].split("\n", 1)[0]


def _exception_keys(violation: Any, *, rejections: bool) -> Iterator[str]:
    for text in _snapshot_entries(violation):
        if isinstance(text, str) and text.startswith("Uncaught") \
                and text.startswith(REJECTION) == rejections:
            yield text.split("\n", 1)[0]


def _server_error_keys(violation: Any) -> Iterator[str]:
    for entry in _snapshot_entries(violation):
        if not isinstance(entry, str):
            continue
        match = SERVER_ERROR.fullmatch(entry)
        if match is None:
            continue
        try:
            url = urllib.parse.urlsplit(match["url"])
        except ValueError:
            continue
        if url.scheme and url.netloc:
            yield f"{SERVER_ERRORS} {match['status']} {url.path or '/'}"


def _violation_keys(violation: dict) -> list[str]:
    """Return the keys of one property violation."""
    name = str(violation.get("name"))
    tree = violation.get("violation")
    if name == CONSOLE_ERRORS:
        keys = list(_console_keys(tree))
    elif name == UNCAUGHT_EXCEPTIONS:
        keys = list(_exception_keys(tree, rejections=False))
    elif name == UNHANDLED_REJECTIONS:
        keys = list(_exception_keys(tree, rejections=True))
    elif name == SERVER_ERRORS:
        keys = list(_server_error_keys(tree))
    else:
        keys = []
    # A violation with no error in its snapshots keeps a line of its name.
    return keys or [name]


def summarize(lines: Iterable[str]) -> list[str]:
    """Return the summary lines of the JSON lines of a trace."""
    counts: dict[str, int] = {}
    first_actions: dict[str, str] = {}
    for line in lines:
        if not line.strip():
            continue
        record = json.loads(line)
        if not isinstance(record, dict) or "metadata" not in record:
            continue
        metadata = record["metadata"]
        keys: set[str] = set()
        for violation in metadata.get("violations") or []:
            keys.update(_violation_keys(violation))
        action = json.dumps(metadata.get("action"), separators=(",", ":"))
        for key in keys:
            counts[key] = counts.get(key, 0) + 1
            first_actions.setdefault(key, action)
    ordered = sorted(counts, key=lambda key: (-counts[key], key))
    return [f"{key}\t{counts[key]}\t{first_actions[key]}" for key in ordered]


class KnownError(NamedTuple):
    """One entry of the known-errors file."""

    issue: str
    pattern: re.Pattern[str]


def parse_known_errors(lines: Iterable[str]) -> list[KnownError]:
    """Return the entries of the lines of a known-errors file.

    Raise ``ValueError`` that names the line number for a line with no
    tab, with no issue before the tab, or with a regular expression
    that does not compile.
    """
    entries = []
    for number, line in enumerate(lines, start=1):
        text = line.rstrip("\r\n")
        if not text.strip() or text.startswith("# "):
            continue
        issue, tab, pattern = text.partition("\t")
        if not tab:
            raise ValueError(f"known errors, line {number}: no tab")
        if not ISSUE.fullmatch(issue):
            raise ValueError(
                f"known errors, line {number}: {issue!r} is not an issue, "
                "write #<n> or <org>/<repo>#<n>")
        try:
            compiled = re.compile(pattern)
        except re.error as error:
            raise ValueError(
                f"known errors, line {number}: {error}") from error
        entries.append(KnownError(issue, compiled))
    return entries


def mark(summary: Iterable[str], known: list[KnownError]) -> list[str]:
    """Prefix each summary line with ``known`` or ``new``."""
    result = []
    for line in summary:
        key = line.split("\t", 1)[0]
        status = "known" if any(
            entry.pattern.fullmatch(key) for entry in known) else "new"
        result.append(f"{status}\t{line}")
    return result


def new_message(
    marked: Iterable[str], build_url: str, known_error: str | None = None,
) -> str | None:
    """Return the text of the message of the ``new`` lines, or ``None``.

    ``known_error`` is the parse error of the known-errors file. With
    one, the message says that each line is ``new`` because of it, and
    the message exists also with no ``new`` line.
    """
    new = [
        line.split("\t", 1)[1] for line in marked
        if line.startswith("new\t")
    ]
    if not new and known_error is None:
        return None
    errors = "error" if len(new) == 1 else "errors"
    body = "".join(f"{line}\n" for line in new)
    cause = "" if known_error is None else (
        "The known-errors file did not parse, so each line is new: "
        f"{known_error}\n")
    text = (
        f"The Bombadil exploration found {len(new)} new {errors}.\n"
        f"Build: {build_url}\n"
        f"{cause}"
    )
    if not new:
        return text
    # A fence longer than each run of backticks in the keys, so that no
    # key closes the fence.
    longest = max(
        (len(run) for run in re.findall(r"`+", body)), default=0)
    fence = "`" * max(3, longest + 1)
    return (
        f"{text}"
        "\n"
        "Each line has the key, the count of states and the action "
        "before the first state.\n"
        "\n"
        f"{fence}text\n{body}{fence}\n"
    )


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Summarize the distinct errors of a Bombadil trace.")
    parser.add_argument("trace", type=pathlib.Path)
    parser.add_argument("summary", type=pathlib.Path)
    parser.add_argument(
        "--known-errors", type=pathlib.Path, default=None,
        help="the known-errors file; with none, each key is new")
    parser.add_argument(
        "--build-url", default="",
        help="the URL of the build, for the message of the new lines")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Write the summary of a trace, and the message of its new lines."""
    try:
        args = _parse_args(sys.argv[1:] if argv is None else argv)
    except SystemExit as error:
        return error.code if isinstance(error.code, int) else 2
    known: list[KnownError] = []
    known_error: str | None = None
    if args.known_errors is not None:
        with args.known_errors.open(encoding="utf-8") as lines:
            try:
                known = parse_known_errors(lines)
            except ValueError as error:
                # Keep the summary: each line is new, the message says
                # why, and the exit is 1.
                print(error, file=sys.stderr)
                known_error = str(error)
    with args.trace.open(encoding="utf-8") as trace:
        marked = mark(summarize(trace), known)
    args.summary.write_text(
        "".join(f"{line}\n" for line in marked), encoding="utf-8")
    message_path = args.summary.parent / NEW_MESSAGE
    message = new_message(marked, args.build_url, known_error)
    if message is None:
        message_path.unlink(missing_ok=True)
    else:
        message_path.write_text(message, encoding="utf-8")
    return 0 if known_error is None else 1


if __name__ == "__main__":
    sys.exit(main())
