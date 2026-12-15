# pylint: disable=W0621,C0116
"""``scripts/bombadil_summary.py`` summarizes a Bombadil trace.

The ``Explore`` stage of ``web_e2e/Jenkinsfile.e2e`` runs the script on
the JSON lines of ``bombadil trace --json``. Each line of the summary is
one distinct error: its key, the count of states and the action before
the first state.
"""
import importlib.util
import json
import pathlib
import sys
from types import ModuleType
from typing import Any

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "bombadil_summary.py"

TYPE_ERROR = (
    "ERROR TypeError: Cannot read properties of undefined "
    "(reading 'annotatorUrl')"
)
CLICK = {"Click": {"fingerprint": {"tag": "button"}, "point": {
    "x": 10.0, "y": 20.0}}}
TYPE_TEXT = {"TypeText": {"text": "chr1:1 A G"}}


@pytest.fixture(scope="module")
def summary() -> ModuleType:
    if not SCRIPT.exists():
        pytest.fail(f"{SCRIPT} is missing")
    spec = importlib.util.spec_from_file_location(
        "bombadil_summary", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def violation(name: str, *values: Any) -> dict:
    """Return a violation of ``always`` as Bombadil writes it.

    Each value is the value of one cell that the condition read.
    """
    snapshots = [
        {"index": index, "name": None, "value": value, "time": 5}
        for index, value in enumerate(values)
    ]
    return {
        "name": name,
        "violation": {"Always": {
            "violation": {"False": {
                "time": 5, "condition": "() => ...",
                "snapshots": snapshots,
            }},
            "subformula": {"Thunk": {
                "function": "() => ...", "negated": False}},
            "start": 0, "end": None, "time": 5,
        }},
    }


def console_errors(*messages: str) -> dict:
    return violation("noConsoleErrors", [
        {"level": "error", "message": message} for message in messages
    ])


def compact(action: Any) -> str:
    return json.dumps(action, separators=(",", ":"))


def state(index: int, action: Any, *violations: dict) -> str:
    """Return one line of ``bombadil trace --json``."""
    metadata = {
        "timestamp": index,
        "action": action,
        "state": {"url": "http://frontend/single-annotation"},
        "snapshots": [],
        "violations": list(violations),
    }
    return json.dumps(
        {"index": index, "metadata": metadata, "payload_bytes": 0})


def test_each_distinct_console_error_has_one_line(
    summary: ModuleType,
) -> None:
    lines = [
        state(0, None),
        state(1, CLICK, console_errors(TYPE_ERROR)),
        state(2, "Reload", console_errors(TYPE_ERROR)),
        state(3, TYPE_TEXT, console_errors("ERROR na")),
    ]

    result = summary.summarize(lines)

    assert result == [
        f"{TYPE_ERROR}\t2\t{compact(CLICK)}",
        f"ERROR na\t1\t{compact(TYPE_TEXT)}",
    ]


def test_a_violation_of_another_property_has_a_line_of_its_name(
    summary: ModuleType,
) -> None:
    lines = [
        state(1, CLICK, violation("noServerErrors", [503])),
        state(2, "Reload", violation("noServerErrors", [502])),
    ]

    result = summary.summarize(lines)

    assert result == [f"noServerErrors\t2\t{compact(CLICK)}"]


def test_a_console_error_has_no_line_for_no_console_errors(
    summary: ModuleType,
) -> None:
    lines = [state(1, CLICK, console_errors("ERROR na"))]

    result = summary.summarize(lines)

    assert [line.split("\t")[0] for line in result] == ["ERROR na"]


def test_a_record_with_no_metadata_is_skipped(summary: ModuleType) -> None:
    lines = [
        state(1, CLICK, console_errors("ERROR na")),
        json.dumps({"error": {"message": "browser crashed"}}),
    ]

    result = summary.summarize(lines)

    assert result == [f"ERROR na\t1\t{compact(CLICK)}"]


def test_uncaught_exceptions_and_rejections_are_keyed_by_first_line(
    summary: ModuleType,
) -> None:
    exceptions = [
        "Uncaught TypeError: a is undefined\n    at f (main.js:1:2)",
        "Uncaught (in promise) Error: HTTP 502\n    at g (main.js:3:4)",
    ]
    lines = [state(
        1, CLICK,
        violation("noUncaughtExceptions", exceptions),
        violation("noUnhandledPromiseRejections", exceptions),
    )]

    result = summary.summarize(lines)

    assert sorted(result) == [
        f"Uncaught (in promise) Error: HTTP 502\t1\t{compact(CLICK)}",
        f"Uncaught TypeError: a is undefined\t1\t{compact(CLICK)}",
    ]


def test_a_multi_line_console_error_is_keyed_by_its_first_line(
    summary: ModuleType,
) -> None:
    lines = [
        state(1, CLICK, console_errors(
            f"{TYPE_ERROR}\n    at f (main.js:1:2)")),
        state(2, "Reload", console_errors(
            f"{TYPE_ERROR}\n    at g (main.js:3:4)")),
    ]

    result = summary.summarize(lines)

    assert result == [f"{TYPE_ERROR}\t2\t{compact(CLICK)}"]


@pytest.mark.parametrize("name", [
    "noConsoleErrors",
    "noUncaughtExceptions",
    "noUnhandledPromiseRejections",
])
def test_a_default_violation_with_no_error_has_a_line_of_its_name(
    summary: ModuleType, name: str,
) -> None:
    lines = [state(1, CLICK, violation(name, "unexpected"))]

    result = summary.summarize(lines)

    assert result == [f"{name}\t1\t{compact(CLICK)}"]


def test_a_key_that_repeats_in_one_state_counts_once(
    summary: ModuleType,
) -> None:
    lines = [state(1, CLICK, console_errors("ERROR na", "ERROR na"))]

    result = summary.summarize(lines)

    assert result == [f"ERROR na\t1\t{compact(CLICK)}"]


def test_main_writes_the_summary_of_a_trace_file(
    summary: ModuleType, tmp_path: pathlib.Path,
) -> None:
    trace = tmp_path / "trace.jsonl"
    trace.write_text("\n".join([
        state(1, CLICK, console_errors("ERROR na")),
        state(2, "Reload", violation("noServerErrors", [502])),
    ]) + "\n", encoding="utf-8")
    out = tmp_path / "exploration-summary.txt"

    code = summary.main([str(trace), str(out)])

    assert code == 0
    assert out.read_text(encoding="utf-8") == (
        f"ERROR na\t1\t{compact(CLICK)}\n"
        f'noServerErrors\t1\t{compact("Reload")}\n'
    )


def test_main_with_a_wrong_count_of_arguments_exits_2(
    summary: ModuleType,
) -> None:
    assert summary.main(["trace.jsonl"]) == 2
