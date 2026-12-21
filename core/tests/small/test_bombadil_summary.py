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


def test_a_server_error_violation_with_no_entry_keeps_its_name(
    summary: ModuleType,
) -> None:
    lines = [
        state(1, CLICK, violation("noServerErrors", [503])),
        state(2, "Reload", violation("noServerErrors", [502])),
    ]

    result = summary.summarize(lines)

    assert result == [f"noServerErrors\t2\t{compact(CLICK)}"]


ANNOTATE = "http://127.0.0.1:8080/api/single_allele/annotate"
ANNOTATE_KEY = "noServerErrors 500 /api/single_allele/annotate"


def test_a_server_error_is_keyed_by_its_status_and_path(
    summary: ModuleType,
) -> None:
    lines = [state(1, CLICK, violation(
        "noServerErrors", [f"500 {ANNOTATE}?x=1"]))]

    result = summary.summarize(lines)

    assert result == [f"{ANNOTATE_KEY}\t1\t{compact(CLICK)}"]


def test_server_errors_on_two_paths_of_one_state_have_two_lines(
    summary: ModuleType,
) -> None:
    lines = [state(1, CLICK, violation("noServerErrors", [
        f"500 {ANNOTATE}?x=1",
        "500 http://127.0.0.1:8080/api/jobs/12",
    ]))]

    result = summary.summarize(lines)

    assert sorted(result) == [
        f"noServerErrors 500 /api/jobs/12\t1\t{compact(CLICK)}",
        f"{ANNOTATE_KEY}\t1\t{compact(CLICK)}",
    ]


def test_a_server_error_key_has_no_query_and_no_fragment(
    summary: ModuleType,
) -> None:
    lines = [
        state(1, CLICK, violation(
            "noServerErrors", [f"500 {ANNOTATE}?x=1"])),
        state(2, "Reload", violation(
            "noServerErrors", [f"500 {ANNOTATE}?x=2#f"])),
    ]

    result = summary.summarize(lines)

    assert result == [f"{ANNOTATE_KEY}\t2\t{compact(CLICK)}"]


def test_a_server_error_with_an_empty_path_has_the_path_slash(
    summary: ModuleType,
) -> None:
    lines = [state(1, CLICK, violation(
        "noServerErrors", ["502 http://127.0.0.1:8080"]))]

    result = summary.summarize(lines)

    assert result == [f"noServerErrors 502 /\t1\t{compact(CLICK)}"]


def test_an_entry_of_another_form_gives_no_server_error_key(
    summary: ModuleType,
) -> None:
    lines = [state(1, CLICK, violation("noServerErrors", [
        "500 http://127.0.0.1:8080/api/x?a=1",
        "500 http://127.0.0.1:8080/api/x?a=2",
        "500 /api/y",
        "500 file:///api/w",
        "500 //127.0.0.1:8080/api/q",
        "500 http://[::1/api",
        "50 http://127.0.0.1:8080/api/z",
        7,
    ]))]

    result = summary.summarize(lines)

    assert result == [f"noServerErrors 500 /api/x\t1\t{compact(CLICK)}"]


def test_a_server_error_violation_with_only_malformed_entries_keeps_its_name(
    summary: ModuleType,
) -> None:
    lines = [state(1, CLICK, violation(
        "noServerErrors", ["500 /api/y", "abc http://127.0.0.1:8080/p"]))]

    result = summary.summarize(lines)

    assert result == [f"noServerErrors\t1\t{compact(CLICK)}"]


def test_a_server_error_entry_of_another_property_gives_no_key(
    summary: ModuleType,
) -> None:
    lines = [state(1, CLICK, violation(
        "loadingSettles", ["500 http://127.0.0.1:8080/api/x"]))]

    result = summary.summarize(lines)

    assert result == [f"loadingSettles\t1\t{compact(CLICK)}"]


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


def test_main_with_no_known_errors_marks_each_line_new(
    summary: ModuleType, tmp_path: pathlib.Path,
) -> None:
    trace = tmp_path / "trace.jsonl"
    trace.write_text("\n".join([
        state(1, CLICK, console_errors("ERROR na")),
        state(2, "Reload", violation(
            "noServerErrors", [f"502 {ANNOTATE}?x=1"])),
    ]) + "\n", encoding="utf-8")
    out = tmp_path / "exploration-summary.txt"

    code = summary.main([str(trace), str(out)])

    assert code == 0
    assert out.read_text(encoding="utf-8") == (
        f"new\tERROR na\t1\t{compact(CLICK)}\n"
        "new\tnoServerErrors 502 /api/single_allele/annotate\t1\t"
        f'{compact("Reload")}\n'
    )


def test_main_with_a_wrong_count_of_arguments_exits_2(
    summary: ModuleType,
) -> None:
    assert summary.main(["trace.jsonl"]) == 2


KNOWN_ERRORS = (
    "# Known errors of the exploration.\n"
    "\n"
    "#2686\tERROR TypeError: Cannot read properties of undefined "
    r"\(reading '(annotatorUrl|get)'\)"
    "\n"
)


def test_a_key_that_an_entry_matches_is_known_and_others_are_new(
    summary: ModuleType,
) -> None:
    known = summary.parse_known_errors(KNOWN_ERRORS.splitlines())
    lines = [
        state(1, CLICK, console_errors(TYPE_ERROR)),
        state(2, CLICK, console_errors(TYPE_ERROR)),
        state(3, TYPE_TEXT, console_errors("ERROR na")),
    ]

    result = summary.mark(summary.summarize(lines), known)

    assert result == [
        f"known\t{TYPE_ERROR}\t2\t{compact(CLICK)}",
        f"new\tERROR na\t1\t{compact(TYPE_TEXT)}",
    ]


def test_an_entry_must_match_the_whole_key(summary: ModuleType) -> None:
    known = summary.parse_known_errors(["#2687\tna"])
    key = (
        "ERROR TypeError: Cannot read properties of undefined "
        "(reading 'name')"
    )
    lines = [state(1, CLICK, console_errors(key))]

    result = summary.mark(summary.summarize(lines), known)

    assert result == [f"new\t{key}\t1\t{compact(CLICK)}"]


def test_an_entry_that_matches_only_the_start_of_a_key_is_new(
    summary: ModuleType,
) -> None:
    known = summary.parse_known_errors(["#2687\tERROR na"])
    key = "ERROR name is undefined"
    lines = [state(1, CLICK, console_errors(key))]

    result = summary.mark(summary.summarize(lines), known)

    assert result == [f"new\t{key}\t1\t{compact(CLICK)}"]


HTTP_ERROR = "ERROR HttpErrorResponse 500 /api/pipelines/user"


def test_an_http_error_response_is_keyed_by_its_status_and_path(
    summary: ModuleType,
) -> None:
    known = summary.parse_known_errors([f"#2712\t{HTTP_ERROR}"])
    lines = [state(1, CLICK, console_errors(HTTP_ERROR))]

    summarized = summary.summarize(lines)
    result = summary.mark(summarized, known)

    assert summarized == [f"{HTTP_ERROR}\t1\t{compact(CLICK)}"]
    assert result == [f"known\t{HTTP_ERROR}\t1\t{compact(CLICK)}"]


def test_comment_lines_and_empty_lines_are_skipped(
    summary: ModuleType,
) -> None:
    lines = ["# a comment", "", "   ", "#2687\tERROR na", "# another"]

    known = summary.parse_known_errors(lines)

    assert [(entry.issue, entry.pattern.pattern) for entry in known] == [
        ("#2687", "ERROR na"),
    ]


@pytest.mark.parametrize("bad", [
    "ERROR na",
    "\tERROR na",
    "2687\tERROR na",
    "see #2687\tERROR na",
    "#2687\tERROR (",
])
def test_a_line_with_no_tab_or_no_issue_is_an_error_naming_the_line(
    summary: ModuleType, bad: str,
) -> None:
    lines = ["# a comment", "#2686\tERROR J: NG01052", bad]

    with pytest.raises(ValueError, match="line 3"):
        summary.parse_known_errors(lines)


REPO_KNOWN_ERRORS = REPO_ROOT / "scripts" / "bombadil_known_errors.txt"


def test_each_entry_of_the_repo_file_compiles_and_names_an_issue(
    summary: ModuleType,
) -> None:
    lines = REPO_KNOWN_ERRORS.read_text(encoding="utf-8").splitlines()

    entries = summary.parse_known_errors(lines)

    assert entries


UNDEFINED = "ERROR TypeError: Cannot read properties of undefined"


@pytest.mark.parametrize("key", [
    f"{UNDEFINED} (reading 'annotatorUrl')",
    f"{UNDEFINED} (reading 'get')",
    f"{UNDEFINED} (reading 'totalAttributes')",
    "ERROR J: NG01052",
    f"{UNDEFINED} (reading 'chromosome')",
])
def test_the_repo_file_marks_each_seed_key_known(
    summary: ModuleType, key: str,
) -> None:
    known = summary.parse_known_errors(
        REPO_KNOWN_ERRORS.read_text(encoding="utf-8").splitlines())

    result = summary.mark([f"{key}\t1\tnull"], known)

    assert result == [f"known\t{key}\t1\tnull"]


BUILD_URL = "https://nemo.seqpipe.org/job/gain-web-e2e/42/"


def write_trace(path: pathlib.Path, *lines: str) -> pathlib.Path:
    path.write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")
    return path


def test_main_writes_a_message_of_the_new_lines(
    summary: ModuleType, tmp_path: pathlib.Path,
) -> None:
    trace = write_trace(
        tmp_path / "trace.jsonl",
        state(1, CLICK, console_errors(TYPE_ERROR)),
        state(2, TYPE_TEXT, console_errors("ERROR na")),
        state(3, "Reload", console_errors("ERROR na")),
    )
    known = tmp_path / "known.txt"
    known.write_text("#2687\tERROR na\n", encoding="utf-8")
    out = tmp_path / "exploration-summary.txt"

    code = summary.main([
        str(trace), str(out),
        "--known-errors", str(known), "--build-url", BUILD_URL,
    ])

    assert code == 0
    assert out.read_text(encoding="utf-8") == (
        f"known\tERROR na\t2\t{compact(TYPE_TEXT)}\n"
        f"new\t{TYPE_ERROR}\t1\t{compact(CLICK)}\n"
    )
    message = (tmp_path / "exploration-new.md").read_text(encoding="utf-8")
    assert message == (
        "The Bombadil exploration found 1 new error.\n"
        f"Build: {BUILD_URL}\n"
        "\n"
        "Each line has the key, the count of states and the action "
        "before the first state.\n"
        "\n"
        "```text\n"
        f"{TYPE_ERROR}\t1\t{compact(CLICK)}\n"
        "```\n"
    )


def test_main_with_only_known_lines_writes_no_message(
    summary: ModuleType, tmp_path: pathlib.Path,
) -> None:
    trace = write_trace(
        tmp_path / "trace.jsonl",
        state(1, CLICK, console_errors("ERROR na")),
    )
    known = tmp_path / "known.txt"
    known.write_text("#2687\tERROR na\n", encoding="utf-8")
    out = tmp_path / "exploration-summary.txt"
    (tmp_path / "exploration-new.md").write_text(
        "a message of an earlier run\n", encoding="utf-8")

    code = summary.main([
        str(trace), str(out),
        "--known-errors", str(known), "--build-url", BUILD_URL,
    ])

    assert code == 0
    assert out.read_text(encoding="utf-8") == (
        f"known\tERROR na\t1\t{compact(CLICK)}\n"
    )
    assert not (tmp_path / "exploration-new.md").exists()


def test_main_with_a_malformed_known_errors_file_keeps_the_summary(
    summary: ModuleType, tmp_path: pathlib.Path,
) -> None:
    trace = write_trace(
        tmp_path / "trace.jsonl",
        state(1, CLICK, console_errors("ERROR na")),
    )
    known = tmp_path / "known.txt"
    known.write_text("#2687 ERROR na\n", encoding="utf-8")
    out = tmp_path / "exploration-summary.txt"

    code = summary.main([
        str(trace), str(out),
        "--known-errors", str(known), "--build-url", BUILD_URL,
    ])

    assert code == 1
    assert out.read_text(encoding="utf-8") == (
        f"new\tERROR na\t1\t{compact(CLICK)}\n"
    )
    message = (tmp_path / "exploration-new.md").read_text(encoding="utf-8")
    assert (
        "The known-errors file did not parse, so each line is new: "
        "known errors, line 1: no tab\n"
    ) in message


def test_main_with_a_malformed_known_errors_file_and_no_error_writes_a_message(
    summary: ModuleType, tmp_path: pathlib.Path,
) -> None:
    trace = write_trace(tmp_path / "trace.jsonl", state(1, CLICK))
    known = tmp_path / "known.txt"
    known.write_text("#2687 ERROR na\n", encoding="utf-8")
    out = tmp_path / "exploration-summary.txt"

    code = summary.main([
        str(trace), str(out),
        "--known-errors", str(known), "--build-url", BUILD_URL,
    ])

    assert code == 1
    assert out.read_text(encoding="utf-8") == ""
    message = (tmp_path / "exploration-new.md").read_text(encoding="utf-8")
    assert message == (
        "The Bombadil exploration found 0 new errors.\n"
        f"Build: {BUILD_URL}\n"
        "The known-errors file did not parse, so each line is new: "
        "known errors, line 1: no tab\n"
    )


def test_a_key_with_backticks_does_not_close_the_fence(
    summary: ModuleType,
) -> None:
    marked = ["new\t```\t1\tnull", "new\tx ```` y\t1\tnull"]

    message = summary.new_message(marked, BUILD_URL)

    assert message.endswith(
        "`````text\n```\t1\tnull\nx ```` y\t1\tnull\n`````\n")
