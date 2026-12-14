# pylint: disable=C0114,C0116
import pytest
from gain import logging


def test_common_stdlib_names_present() -> None:
    for name in (
        "getLogger", "Handler", "Formatter", "StreamHandler", "FileHandler",
        "Logger", "LogRecord", "NullHandler", "basicConfig", "addLevelName",
        "getLevelName", "DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL",
        "NOTSET",
    ):
        assert hasattr(logging, name), f"missing stdlib name: {name}"


def test_non_all_stdlib_names_present() -> None:
    # These are not in stdlib ``logging.__all__``, so the star import does not
    # re-export them; they must be explicitly re-imported for the drop-in
    # replacement to keep working (``logging.root`` especially is common).
    for name in ("root", "RootLogger", "Filterer"):
        assert hasattr(logging, name), f"missing stdlib name: {name}"


def test_custom_levels_present() -> None:
    assert logging.TRACE == 5
    assert logging.USER_INFO == 25


def test_getlogger_returns_logger_with_custom_methods() -> None:
    logger = logging.getLogger("gain.test.proxy")
    assert callable(logger.trace)
    assert callable(logger.user_info)


def test_getlogger_trace_and_user_info_emit_records(
    caplog: pytest.LogCaptureFixture,
) -> None:
    logger = logging.getLogger("gain.test.proxy.emit")

    with caplog.at_level(logging.TRACE, logger="gain.test.proxy.emit"):
        logger.trace("trace through the proxy")
        logger.user_info("user info through the proxy")

    assert [(r.levelno, r.message) for r in caplog.records] == [
        (logging.TRACE, "trace through the proxy"),
        (logging.USER_INFO, "user info through the proxy"),
    ]


def test_getlevelnamesmapping_reexported() -> None:
    # 3.11+ stdlib helper; must survive the robust re-export.
    mapping = logging.getLevelNamesMapping()
    assert mapping["TRACE"] == 5
    assert mapping["USER_INFO"] == 25
