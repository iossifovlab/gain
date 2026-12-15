# pylint: disable=W0621,C0114,C0116
# The gain test header: pytest fixtures shadow their names (W0621), and
# test modules and functions carry no docstrings (C0114, C0116).
"""``ZulipHandler`` posts log records to a Zulip stream (gain#2002).

The tests observe the handler the only way Zulip would: a local
``http.server`` stands in for ``<site>/api/v1/messages`` and records
each POST.  No mock replaces the HTTP call.
"""
from __future__ import annotations

import base64
import re
import socket
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs

import pytest
from gain import logging
from gain.utils.zulip_logging import ZulipFilter, ZulipHandler, zulip_logger

BOT_EMAIL = "gain-bot@zulip.example"
API_KEY = "s3cr3t-api-key"
STREAM = "gain-alerts"
TOPIC = "gain-test"


@dataclass(frozen=True)
class Post:
    path: str
    authorization: str
    form: dict[str, str]


class _CaptureHandler(BaseHTTPRequestHandler):
    # ``http.server`` dispatches a POST to the method named ``do_POST``.
    def do_POST(self) -> None:  # pylint: disable=invalid-name
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length).decode("utf-8")
        # The stub types ``self.server`` as ``BaseServer``, but this handler
        # only ever serves a ``_CaptureServer``.
        server = self.server
        assert isinstance(server, _CaptureServer)
        post = Post(
            path=self.path,
            authorization=self.headers.get("Authorization", ""),
            form={k: v[0] for k, v in parse_qs(raw).items()},
        )
        server.posts.append(post)
        failing = (server.failing_prefix is not None
                   and post.form.get("content", "").startswith(
                       server.failing_prefix))
        self.send_response(500 if failing else server.status)
        self.send_header("Content-Length", "0")
        self.end_headers()


def _raise_value_error(message: str) -> None:
    raise ValueError(message)


class _CaptureServer(HTTPServer):
    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _CaptureHandler)
        self.posts: list[Post] = []
        self.status = 200
        # A post whose content starts with this prefix gets a 500.
        self.failing_prefix: str | None = None

    @property
    def site(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}"


@pytest.fixture
def zulip_server() -> Iterator[_CaptureServer]:
    server = _CaptureServer()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    server.server_close()
    thread.join()


class _CountingZulipHandler(ZulipHandler):
    """Count the ``handleError`` calls instead of printing to stderr.

    The handler posts one record in each window of the given ``clock``.
    """

    def __init__(
        self, site: str, clock: Callable[[], float] = time.monotonic,
    ) -> None:
        super().__init__(
            site, BOT_EMAIL, API_KEY, STREAM, TOPIC,
            max_posts=1, window_seconds=600, clock=clock)
        self.errors: list[logging.LogRecord] = []

    def handleError(self, record: logging.LogRecord) -> None:
        self.errors.append(record)


def _refused_site() -> str:
    """Return the origin of a localhost port that nothing listens on."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    return f"http://127.0.0.1:{port}"


def _log_exception_through(handler: ZulipHandler) -> None:
    logger = logging.getLogger("gain_test.zulip_logging.failure")
    logger.propagate = False
    logger.addHandler(handler)
    try:
        try:
            _raise_value_error("kaput")
        except ValueError:
            logger.exception("boom")
    finally:
        logger.removeHandler(handler)


def _handler(site: str) -> ZulipHandler:
    return ZulipHandler(site, BOT_EMAIL, API_KEY, STREAM, TOPIC)


@pytest.fixture
def test_logger(
    zulip_server: _CaptureServer,
) -> Iterator[logging.Logger]:
    logger = logging.getLogger("gain_test.zulip_logging")
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    handler = _handler(zulip_server.site)
    logger.addHandler(handler)
    yield logger
    logger.removeHandler(handler)


@pytest.fixture
def gain_root_handler(
    zulip_server: _CaptureServer,
) -> Iterator[ZulipHandler]:
    """Attach the handler to ``gain``, the parent of every gain logger."""
    gain_logger = logging.getLogger("gain")
    saved_level = gain_logger.level
    gain_logger.setLevel(logging.DEBUG)
    handler = _handler(zulip_server.site)
    gain_logger.addHandler(handler)
    yield handler
    gain_logger.removeHandler(handler)
    gain_logger.setLevel(saved_level)


def test_exception_posts_the_traceback_to_the_stream(
    zulip_server: _CaptureServer, test_logger: logging.Logger,
) -> None:
    try:
        _raise_value_error("kaput")
    except ValueError:
        test_logger.exception("boom")

    assert len(zulip_server.posts) == 1
    post = zulip_server.posts[0]
    expected_auth = base64.b64encode(
        f"{BOT_EMAIL}:{API_KEY}".encode()).decode()
    assert post.path == "/api/v1/messages"
    assert post.authorization == f"Basic {expected_auth}"
    assert post.form["type"] == "stream"
    assert post.form["to"] == STREAM
    assert post.form["topic"] == TOPIC
    content = post.form["content"]
    assert content.startswith(
        f"**ERROR {TOPIC} gain_test.zulip_logging: boom**\n\n````\n")
    assert "boom" in content
    assert "Traceback (most recent call last):" in content
    assert "ValueError: kaput" in content
    assert content.endswith("\n````")


def test_error_without_exc_info_posts_nothing(
    zulip_server: _CaptureServer, test_logger: logging.Logger,
) -> None:
    test_logger.error("x")

    assert zulip_server.posts == []


def test_warning_with_exc_info_posts_nothing(
    zulip_server: _CaptureServer, test_logger: logging.Logger,
) -> None:
    try:
        _raise_value_error("kaput")
    except ValueError:
        test_logger.warning("x", exc_info=True)

    assert zulip_server.posts == []


@pytest.mark.usefixtures("gain_root_handler")
def test_zulip_logger_info_posts(zulip_server: _CaptureServer) -> None:
    zulip_logger().info("re-index done")

    assert len(zulip_server.posts) == 1
    content = zulip_server.posts[0].form["content"]
    assert content.startswith(f"**INFO {TOPIC} gain.zulip: re-index done**")


@pytest.mark.usefixtures("gain_root_handler")
def test_other_gain_logger_info_posts_nothing(
    zulip_server: _CaptureServer,
) -> None:
    logging.getLogger("gain.other").info("x")

    assert zulip_server.posts == []


def test_django_security_exception_posts_nothing(
    zulip_server: _CaptureServer,
) -> None:
    logger = logging.getLogger("django.security.DisallowedHost")
    handler = _handler(zulip_server.site)
    logger.addHandler(handler)
    try:
        try:
            _raise_value_error("bad host")
        except ValueError:
            logger.exception("Invalid HTTP_HOST header")
    finally:
        logger.removeHandler(handler)

    assert zulip_server.posts == []


@pytest.mark.usefixtures("gain_root_handler")
def test_zulip_topic_extra_overrides_the_handler_topic(
    zulip_server: _CaptureServer,
) -> None:
    zulip_logger().info("x", extra={"zulip_topic": "re-index"})

    assert [p.form["topic"] for p in zulip_server.posts] == ["re-index"]
    assert zulip_server.posts[0].form["content"].startswith(
        "**INFO re-index gain.zulip: x**")


@pytest.mark.usefixtures("gain_root_handler")
def test_message_without_extra_posts_with_the_handler_topic(
    zulip_server: _CaptureServer,
) -> None:
    zulip_logger().info("x")

    assert [p.form["topic"] for p in zulip_server.posts] == [TOPIC]


def test_server_error_calls_handle_error_once(
    zulip_server: _CaptureServer,
) -> None:
    zulip_server.status = 500
    handler = _CountingZulipHandler(zulip_server.site)

    _log_exception_through(handler)

    assert len(zulip_server.posts) == 1
    assert [r.getMessage() for r in handler.errors] == ["boom"]


def test_refused_connection_calls_handle_error_once() -> None:
    handler = _CountingZulipHandler(_refused_site())

    _log_exception_through(handler)

    assert [r.getMessage() for r in handler.errors] == ["boom"]


def test_exception_outside_an_except_block_posts_nothing(
    zulip_server: _CaptureServer, test_logger: logging.Logger,
) -> None:
    # The test logs with ``exc_info`` and no active exception on purpose:
    # the record then carries ``(None, None, None)``.
    test_logger.exception(  # ruff: ignore[log-exception-outside-except-handler]
        "no active exception")
    test_logger.error(
        "no active exception",
        exc_info=True,  # ruff: ignore[exc-info-outside-except-handler]
    )

    assert zulip_server.posts == []


@pytest.mark.usefixtures("gain_root_handler")
def test_zulip_logger_child_info_posts(zulip_server: _CaptureServer) -> None:
    logging.getLogger("gain.zulip.reindex").info("x")

    assert len(zulip_server.posts) == 1
    assert zulip_server.posts[0].form["content"].startswith(
        f"**INFO {TOPIC} gain.zulip.reindex: x**")


@pytest.mark.usefixtures("gain_root_handler")
def test_zulip_lookalike_logger_info_posts_nothing(
    zulip_server: _CaptureServer,
) -> None:
    logging.getLogger("gain.zulipx").info("x")

    assert zulip_server.posts == []


def test_django_security_lookalike_exception_posts(
    zulip_server: _CaptureServer,
) -> None:
    logger = logging.getLogger("django.security_extra")
    handler = _handler(zulip_server.site)
    logger.addHandler(handler)
    try:
        try:
            _raise_value_error("kaput")
        except ValueError:
            logger.exception("boom")
    finally:
        logger.removeHandler(handler)

    assert len(zulip_server.posts) == 1
    assert zulip_server.posts[0].form["content"].startswith(
        f"**ERROR {TOPIC} django.security_extra: boom**")


def test_critical_with_exc_info_posts(
    zulip_server: _CaptureServer, test_logger: logging.Logger,
) -> None:
    try:
        _raise_value_error("kaput")
    except ValueError:
        test_logger.critical("boom", exc_info=True)

    assert len(zulip_server.posts) == 1
    assert zulip_server.posts[0].form["content"].startswith(
        f"**CRITICAL {TOPIC} gain_test.zulip_logging: boom**\n\n````\n")


@pytest.mark.usefixtures("gain_root_handler")
def test_multi_line_message_puts_only_its_first_line_in_the_title(
    zulip_server: _CaptureServer,
) -> None:
    zulip_logger().info("first line\nsecond line")

    content = zulip_server.posts[0].form["content"]
    title, body = content.split("\n\n", 1)
    assert title == f"**INFO {TOPIC} gain.zulip: first line**"
    assert body == "````\nfirst line\nsecond line\n````"


class _FakeClock:
    """A monotonic clock that moves only when the test advances it."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def clock() -> _FakeClock:
    return _FakeClock()


@pytest.fixture
def throttled_logger(
    zulip_server: _CaptureServer, clock: _FakeClock,
) -> Iterator[logging.Logger]:
    logger = logging.getLogger("gain.zulip.throttle_test")
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    handler = ZulipHandler(
        zulip_server.site, BOT_EMAIL, API_KEY, STREAM, TOPIC,
        max_posts=10, window_seconds=600, clock=clock)
    logger.addHandler(handler)
    yield logger
    logger.removeHandler(handler)


def _titles(server: _CaptureServer) -> list[str]:
    return [p.form["content"].split("\n", 1)[0] for p in server.posts]


def _record_title(message: str) -> str:
    return f"**INFO {TOPIC} gain.zulip.throttle_test: {message}**"


def test_flood_posts_max_posts_then_one_summary_after_the_window(
    zulip_server: _CaptureServer,
    throttled_logger: logging.Logger,
    clock: _FakeClock,
) -> None:
    for i in range(25):
        throttled_logger.info("record %d", i)
    clock.advance(600)
    throttled_logger.info("after the window")

    expected = [_record_title(f"record {i}") for i in range(10)]
    expected += [
        f"**{TOPIC}: suppressed 15 messages in the last 10 min**",
        _record_title("after the window"),
    ]
    assert _titles(zulip_server) == expected
    assert len(zulip_server.posts) == 12


def test_window_without_suppressed_records_posts_no_summary(
    zulip_server: _CaptureServer,
    throttled_logger: logging.Logger,
    clock: _FakeClock,
) -> None:
    for i in range(9):
        throttled_logger.info("record %d", i)
    clock.advance(600)
    throttled_logger.info("after the window")

    expected = [_record_title(f"record {i}") for i in range(9)]
    expected.append(_record_title("after the window"))
    assert _titles(zulip_server) == expected


def test_window_after_a_summary_allows_max_posts_again(
    zulip_server: _CaptureServer,
    throttled_logger: logging.Logger,
    clock: _FakeClock,
) -> None:
    for i in range(11):
        throttled_logger.info("first %d", i)
    clock.advance(600)
    for i in range(11):
        throttled_logger.info("second %d", i)
    clock.advance(600)
    throttled_logger.info("third")

    second = [_record_title(f"second {i}") for i in range(10)]
    summary = f"**{TOPIC}: suppressed 1 messages in the last 10 min**"
    assert _titles(zulip_server)[10:] == [
        summary,
        *second,
        summary,
        _record_title("third"),
    ]


def test_refused_post_counts_against_the_window(clock: _FakeClock) -> None:
    handler = _CountingZulipHandler(_refused_site(), clock=clock)

    _log_exception_through(handler)
    _log_exception_through(handler)

    assert [r.getMessage() for r in handler.errors] == ["boom"]


_SUMMARY_PREFIX = f"**{TOPIC}: suppressed"


def test_failed_summary_still_posts_the_record(
    zulip_server: _CaptureServer,
    throttled_logger: logging.Logger,
    clock: _FakeClock,
) -> None:
    for i in range(11):
        throttled_logger.info("record %d", i)
    zulip_server.failing_prefix = _SUMMARY_PREFIX
    clock.advance(600)

    throttled_logger.info("after the window")

    assert _titles(zulip_server)[10:] == [
        f"**{TOPIC}: suppressed 1 messages in the last 10 min**",
        _record_title("after the window"),
    ]


def test_failed_summary_keeps_its_count_for_the_next_summary(
    zulip_server: _CaptureServer,
    throttled_logger: logging.Logger,
    clock: _FakeClock,
) -> None:
    for i in range(11):
        throttled_logger.info("first %d", i)
    zulip_server.failing_prefix = _SUMMARY_PREFIX
    clock.advance(600)
    throttled_logger.info("second")
    zulip_server.failing_prefix = None
    clock.advance(600)

    throttled_logger.info("third")

    summary = f"**{TOPIC}: suppressed 1 messages in the last 10 min**"
    assert _titles(zulip_server)[10:] == [
        summary,
        _record_title("second"),
        summary,
        _record_title("third"),
    ]


def test_exception_quoting_a_url_posts_it_without_credentials(
    zulip_server: _CaptureServer, test_logger: logging.Logger,
) -> None:
    try:
        _raise_value_error("fetch https://user:secret@host/path failed")
    except ValueError:
        test_logger.exception("boom")

    content = zulip_server.posts[0].form["content"]
    assert "secret" not in content
    assert "host/path" in content


def _long_message(length: int) -> str:
    """Return a message of ``length`` characters with a distinct last line."""
    lines = [f"line {i:05d} " + "x" * 68 for i in range(length // 80 + 1)]
    message = "\n".join(lines)[:length - len("\nlast line")]
    return f"{message}\nlast line"


@pytest.mark.usefixtures("gain_root_handler")
def test_long_record_is_cut_from_the_front_of_the_body(
    zulip_server: _CaptureServer,
) -> None:
    message = _long_message(14_000)
    assert len(message) == 14_000

    zulip_logger().info(message)

    content = zulip_server.posts[0].form["content"]
    lines = content.split("\n")
    assert len(content) <= 10_000
    assert lines[0] == f"**INFO {TOPIC} gain.zulip: line 00000 {'x' * 68}**"
    assert lines[1:3] == ["", "````"]
    assert re.fullmatch(r"\.\.\. \(cut \d+ characters\)", lines[3])
    assert lines[-2:] == ["last line", "````"]
    assert content.count("````") == 2


@pytest.mark.usefixtures("gain_root_handler")
def test_record_under_the_limit_posts_without_a_cut_marker(
    zulip_server: _CaptureServer,
) -> None:
    message = _long_message(9_000)

    zulip_logger().info(message)

    content = zulip_server.posts[0].form["content"]
    assert "(cut " not in content
    assert content.endswith(f"````\n{message}\n````")


@pytest.mark.usefixtures("gain_root_handler")
def test_title_keeps_its_bold_close_after_a_url_query_is_stripped(
    zulip_server: _CaptureServer,
) -> None:
    zulip_logger().info("fetch https://host/f?X-Amz-Signature=abc")

    content = zulip_server.posts[0].form["content"]
    assert content.split("\n")[0] == (
        f"**INFO {TOPIC} gain.zulip: fetch https://host/f**")


@pytest.mark.usefixtures("gain_root_handler")
def test_long_first_line_is_cut_to_the_limit(
    zulip_server: _CaptureServer,
) -> None:
    message = "x" * 13_990 + "last chars"

    zulip_logger().info(message)

    content = zulip_server.posts[0].form["content"]
    lines = content.split("\n")
    assert len(content) <= 10_000
    assert lines[0].startswith(f"**INFO {TOPIC} gain.zulip: xxx")
    assert lines[0].endswith("...**")
    assert lines[1:3] == ["", "````"]
    assert re.fullmatch(r"\.\.\. \(cut \d+ characters\)", lines[3])
    assert lines[-2].endswith("xlast chars")
    assert lines[-1] == "````"
    assert content.count("````") == 2


@pytest.mark.parametrize("max_chars", [40, 60, 100])
def test_small_limit_still_bounds_the_content(
    zulip_server: _CaptureServer, max_chars: int,
) -> None:
    logger = logging.getLogger("gain_test.zulip_logging.small")
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    handler = ZulipHandler(
        zulip_server.site, BOT_EMAIL, API_KEY, STREAM, TOPIC,
        max_chars=max_chars)
    logger.addHandler(handler)
    try:
        try:
            _raise_value_error("y" * 500)
        except ValueError:
            logger.exception("z" * 500)
    finally:
        logger.removeHandler(handler)

    content = zulip_server.posts[0].form["content"]
    assert len(content) <= max_chars
    assert content.endswith("y" * 3 + "\n````")
    assert content.count("````") == 2


_BOUNDARY_LIMIT = 2_000
_BOUNDARY_HEAD = (
    f"**INFO {TOPIC} gain.zulip.boundary_test: first**\n\n````\n")
_BOUNDARY_TAIL = "\n````"
_BOUNDARY_BUDGET = _BOUNDARY_LIMIT - len(_BOUNDARY_HEAD) - len(_BOUNDARY_TAIL)


def _boundary_message(length: int) -> str:
    """Return a message of ``length`` characters with the first line
    ``first`` and distinct later lines."""
    lines = ["first"] + [f"line {i:05d}" for i in range(length // 11 + 1)]
    message = "\n".join(lines)[:length]
    assert len(message) == length
    return message


def _post_with_boundary_limit(
    zulip_server: _CaptureServer, message: str,
) -> str:
    logger = logging.getLogger("gain.zulip.boundary_test")
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    handler = ZulipHandler(
        zulip_server.site, BOT_EMAIL, API_KEY, STREAM, TOPIC,
        max_chars=_BOUNDARY_LIMIT)
    logger.addHandler(handler)
    try:
        logger.info(message)
    finally:
        logger.removeHandler(handler)
    return zulip_server.posts[0].form["content"]


def test_record_of_exactly_the_limit_posts_without_a_cut_marker(
    zulip_server: _CaptureServer,
) -> None:
    message = _boundary_message(_BOUNDARY_BUDGET)

    content = _post_with_boundary_limit(zulip_server, message)

    assert content == f"{_BOUNDARY_HEAD}{message}{_BOUNDARY_TAIL}"
    assert len(content) == _BOUNDARY_LIMIT


# The marker ``... (cut <N> characters)\n`` has 22 characters plus the
# digits of N, so N is the overflow plus 24 or more. An overflow of 75
# cuts 99 characters, an overflow of 76 cuts 101: the marker gains a
# digit. An overflow of 975 crosses from three to four digits.
@pytest.mark.parametrize(
    ("overflow", "expected_cut"),
    [(1, 25), (75, 99), (76, 101), (974, 999), (975, 1001)])
def test_record_over_the_limit_cuts_exactly_the_overflow_and_the_marker(
    zulip_server: _CaptureServer,
    overflow: int, expected_cut: int,
) -> None:
    message = _boundary_message(_BOUNDARY_BUDGET + overflow)

    content = _post_with_boundary_limit(zulip_server, message)

    assert content.startswith(_BOUNDARY_HEAD)
    assert content.endswith(_BOUNDARY_TAIL)
    body = content[len(_BOUNDARY_HEAD):-len(_BOUNDARY_TAIL)]
    marker, kept = body.split("\n", 1)
    assert marker == f"... (cut {expected_cut} characters)"
    assert message.endswith(kept)
    assert len(message) - len(kept) == expected_cut
    assert len(content) == _BOUNDARY_LIMIT


def test_last_line_over_the_limit_keeps_its_end(
    zulip_server: _CaptureServer,
) -> None:
    logger = logging.getLogger("gain_test.zulip_logging.long_last_line")
    logger.propagate = False
    handler = ZulipHandler(
        zulip_server.site, BOT_EMAIL, API_KEY, STREAM, TOPIC,
        max_chars=1_000)
    logger.addHandler(handler)
    try:
        try:
            _raise_value_error("y" * 2_000 + " end of message")
        except ValueError:
            logger.exception("boom")
    finally:
        logger.removeHandler(handler)

    content = zulip_server.posts[0].form["content"]
    lines = content.split("\n")
    assert len(content) == 1_000
    assert re.fullmatch(r"\.\.\. \(cut \d+ characters\)", lines[3])
    assert lines[4].startswith("yyy")
    assert lines[-2].endswith("y end of message")


TOPIC_A = "topic-a"
TOPIC_B = "topic-b"


def _log_in(logger: logging.Logger, topic: str, message: str) -> None:
    logger.info(message, extra={"zulip_topic": topic})


def _topic_titles(server: _CaptureServer) -> list[tuple[str, str]]:
    return [
        (p.form["topic"], p.form["content"].split("\n", 1)[0])
        for p in server.posts
    ]


@pytest.fixture
def throttled_handler(throttled_logger: logging.Logger) -> ZulipHandler:
    # pytest 9.1 also attaches its ``LogCaptureHandler`` to each logger
    # that does not propagate, so the ``ZulipHandler`` is not always first.
    return next(
        handler for handler in throttled_logger.handlers
        if isinstance(handler, ZulipHandler))


def _summaries(server: _CaptureServer) -> list[tuple[str, str]]:
    return [
        (topic, title) for topic, title in _topic_titles(server)
        if " suppressed " in title
    ]


def _summary(topic: str, count: int) -> tuple[str, str]:
    return (
        topic, f"**{topic}: suppressed {count} messages in the last 10 min**")


def test_flood_in_one_topic_does_not_suppress_another_topic(
    zulip_server: _CaptureServer, throttled_logger: logging.Logger,
) -> None:
    for i in range(13):
        _log_in(throttled_logger, TOPIC_A, f"a {i}")

    _log_in(throttled_logger, TOPIC_B, "b")

    assert len(zulip_server.posts) == 11
    assert _topic_titles(zulip_server)[-1] == (
        TOPIC_B, f"**INFO {TOPIC_B} gain.zulip.throttle_test: b**")


def test_summary_posts_to_the_topic_of_the_suppressed_records(
    zulip_server: _CaptureServer,
    throttled_logger: logging.Logger,
    clock: _FakeClock,
) -> None:
    for i in range(13):
        _log_in(throttled_logger, TOPIC_A, f"a {i}")
    clock.advance(600)

    _log_in(throttled_logger, TOPIC_A, "after the window")

    assert _summaries(zulip_server) == [_summary(TOPIC_A, 3)]


def test_flush_posts_one_summary_to_each_flooded_topic(
    zulip_server: _CaptureServer,
    throttled_logger: logging.Logger,
    throttled_handler: ZulipHandler,
) -> None:
    for i in range(13):
        _log_in(throttled_logger, TOPIC_A, f"a {i}")
    for i in range(15):
        _log_in(throttled_logger, TOPIC_B, f"b {i}")

    throttled_handler.flush()

    assert _summaries(zulip_server) == [
        _summary(TOPIC_A, 3), _summary(TOPIC_B, 5)]


def test_close_posts_the_pending_summary_once(
    zulip_server: _CaptureServer,
    throttled_logger: logging.Logger,
    throttled_handler: ZulipHandler,
) -> None:
    for i in range(13):
        _log_in(throttled_logger, TOPIC_A, f"a {i}")

    throttled_handler.close()
    throttled_handler.close()

    assert _summaries(zulip_server) == [_summary(TOPIC_A, 3)]


def test_flush_without_suppressed_records_posts_nothing(
    zulip_server: _CaptureServer,
    throttled_logger: logging.Logger,
    throttled_handler: ZulipHandler,
) -> None:
    for i in range(10):
        _log_in(throttled_logger, TOPIC_A, f"a {i}")
    posted = len(zulip_server.posts)

    throttled_handler.flush()

    assert len(zulip_server.posts) == posted


def test_records_after_flush_stay_suppressed_in_the_same_window(
    zulip_server: _CaptureServer,
    throttled_logger: logging.Logger,
    throttled_handler: ZulipHandler,
) -> None:
    for i in range(13):
        _log_in(throttled_logger, TOPIC_A, f"a {i}")
    throttled_handler.flush()
    posted = len(zulip_server.posts)

    for i in range(2):
        _log_in(throttled_logger, TOPIC_A, f"later {i}")
    assert len(zulip_server.posts) == posted
    throttled_handler.flush()

    assert _summaries(zulip_server) == [
        _summary(TOPIC_A, 3), _summary(TOPIC_A, 2)]


def test_failed_summary_in_close_calls_handle_error_and_does_not_raise(
    zulip_server: _CaptureServer, clock: _FakeClock,
) -> None:
    handler = _CountingZulipHandler(zulip_server.site, clock=clock)
    _log_exception_through(handler)
    _log_exception_through(handler)
    zulip_server.failing_prefix = f"**{TOPIC}: suppressed"

    handler.close()

    assert _summaries(zulip_server) == [_summary(TOPIC, 1)]
    assert len(handler.errors) == 1


def test_filter_passes_an_exception_type_without_a_value() -> None:
    record = logging.makeLogRecord({
        "name": "gain_test.zulip_logging",
        "levelno": logging.ERROR,
        "levelname": "ERROR",
        "msg": "boom",
        "exc_info": (ValueError, None, None),
    })

    assert ZulipFilter().filter(record)


def _post_to_clip_test(
    zulip_server: _CaptureServer, message: str, max_chars: int,
) -> str:
    logger = logging.getLogger("gain.zulip.clip_test")
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    handler = ZulipHandler(
        zulip_server.site, BOT_EMAIL, API_KEY, STREAM, TOPIC,
        max_chars=max_chars)
    logger.addHandler(handler)
    try:
        logger.info(message)
    finally:
        logger.removeHandler(handler)
    return zulip_server.posts[0].form["content"]


# A ``max_chars`` of 2,000 gives a title limit of 2_000 // 4 - 4 = 496.
_CLIP_TEST_PREFIX = f"INFO {TOPIC} gain.zulip.clip_test: "
_CLIP_TEST_LIMIT = 496


def test_title_of_exactly_the_clip_limit_stays_whole(
    zulip_server: _CaptureServer,
) -> None:
    first_line = "x" * (_CLIP_TEST_LIMIT - len(_CLIP_TEST_PREFIX))

    content = _post_to_clip_test(zulip_server, first_line, 2_000)

    assert content.split("\n")[0] == f"**{_CLIP_TEST_PREFIX}{first_line}**"


def test_title_of_one_over_the_clip_limit_ends_with_dots(
    zulip_server: _CaptureServer,
) -> None:
    first_line = "x" * (_CLIP_TEST_LIMIT - len(_CLIP_TEST_PREFIX) + 1)
    kept = "x" * (_CLIP_TEST_LIMIT - len(_CLIP_TEST_PREFIX) - 3)

    content = _post_to_clip_test(zulip_server, first_line, 2_000)

    assert content.split("\n")[0] == f"**{_CLIP_TEST_PREFIX}{kept}...**"


def test_clip_limit_of_zero_posts_an_empty_title_and_body(
    zulip_server: _CaptureServer,
) -> None:
    # A ``max_chars`` of 16 gives a title limit of 16 // 4 - 4 = 0. The
    # head ``****\n\n````\n`` and the tail then fill all 16 characters.
    content = _post_to_clip_test(zulip_server, "message", 16)

    assert content == "****\n\n````\n\n````"


def test_clip_limit_of_three_posts_only_the_dots(
    zulip_server: _CaptureServer,
) -> None:
    # A ``max_chars`` of 28 gives a title limit of 28 // 4 - 4 = 3.
    content = _post_to_clip_test(zulip_server, "m", 28)

    assert content == "**...**\n\n````\nm\n````"


# The body below has 50 characters, so each cut line reads
# ``... (cut <N> characters)\n`` with a two-digit N: 24 characters.
_CUT_TEST_BODY = "".join(f"{i:02d}" for i in range(25))


def test_body_budget_of_exactly_the_cut_line_holds_only_the_cut_line(
    zulip_server: _CaptureServer,
) -> None:
    # A ``max_chars`` of 48 gives a title limit of 8 and the head
    # ``**INFO ...**\n\n````\n`` of 19 characters: the budget is 24.
    content = _post_to_clip_test(zulip_server, _CUT_TEST_BODY, 48)

    assert content == "**INFO ...**\n\n````\n... (cut 50 characters)\n\n````"


def test_body_budget_of_one_under_the_cut_line_keeps_the_body_end(
    zulip_server: _CaptureServer,
) -> None:
    # A ``max_chars`` of 46 gives a title limit of 7 and the head
    # ``**INFO...**\n\n````\n`` of 18 characters: the budget is 23.
    content = _post_to_clip_test(zulip_server, _CUT_TEST_BODY, 46)

    assert content == f"**INFO...**\n\n````\n{_CUT_TEST_BODY[-23:]}\n````"
