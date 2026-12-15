"""Summarize the distinct errors of a Bombadil trace.

Usage: ``python3 bombadil_summary.py <trace.jsonl> <summary.txt>``

The ``Explore`` stage of ``web_e2e/Jenkinsfile.e2e`` runs the script on
a ``builder`` agent, outside of a CI image, so the script uses the
Python standard library only. The input is the output of
``bombadil trace --json``: one JSON object for each state, with the
metadata of the state under the key ``metadata``. The script skips a
record without that key, for example the error record at the end of
the trace.

The summary has one line for each distinct key, with three fields
separated by tabs:

1. The key.
2. The count of states that have the key.
3. The action before the first state that has the key, as compact JSON.

The key of a console error is the first line of its message, which
Bombadil joins from the arguments of the call with spaces. The key of
an uncaught exception or of an unhandled rejection is the first line
of its message. The key of a violation of any other property is the
name of the property. A violation of a default error property with no
error in its snapshots also gets the name of the property as its key.
"""
import json
import sys
from collections.abc import Iterable, Iterator
from typing import Any

USAGE = "Usage: python3 bombadil_summary.py <trace.jsonl> <summary.txt>"

# The violation of each of these default properties of Bombadil repeats
# the errors that it found. The errors are the keys, so the property
# itself gets no line.
CONSOLE_ERRORS = "noConsoleErrors"
UNCAUGHT_EXCEPTIONS = "noUncaughtExceptions"
UNHANDLED_REJECTIONS = "noUnhandledPromiseRejections"

# Bombadil formats an uncaught exception as text that starts with
# "Uncaught", and an unhandled rejection as text that starts with this.
REJECTION = "Uncaught (in promise)"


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


def main(argv: list[str] | None = None) -> int:
    """Write the summary of the trace ``argv[0]`` to ``argv[1]``."""
    args = sys.argv[1:] if argv is None else argv
    if len(args) != len(("trace", "summary")):
        print(USAGE, file=sys.stderr)
        return 2
    with open(args[0], encoding="utf-8") as trace:
        summary = summarize(trace)
    with open(args[1], "w", encoding="utf-8") as out:
        out.writelines(f"{line}\n" for line in summary)
    return 0


if __name__ == "__main__":
    sys.exit(main())
