# pylint: disable=C0114,C0116,W0621,W0613
import json
import re
from importlib.metadata import version

import pytest
from django.contrib.sessions.models import Session
from django.test import Client
from gain.utils.zulip_logging import ZulipHandler
from pytest_django.fixtures import SettingsWrapper

from web_annotation.tests.test_settings_zulip import (
    _CaptureServer,
    live_zulip_handler,
    restore_settings_default,
    zulip_server,
)

__all__ = ["live_zulip_handler", "restore_settings_default", "zulip_server"]

CLIENT_ERRORS = "/api/client_errors"
WEB_UI_LOGGER = "gain.zulip.web_ui"
CAPS = {
    "name": 128,
    "message": 1024,
    "stack": 5120,
    "url": 2048,
    "userAgent": 512,
}


def _report(**fields: str) -> dict[str, str]:
    """Build a valid report. ``fields`` replaces single values."""
    return {
        "name": "TypeError",
        "message": "a is undefined",
        "stack": "TypeError: a is undefined\n    at main.js:1:2",
        "url": "https://gain.example.org/jobs",
        "userAgent": "Mozilla/5.0 (X11; Linux x86_64)",
        **fields,
    }


def test_a_report_posts_one_message_to_the_topic_of_the_web_ui(
    zulip_server: _CaptureServer,
    live_zulip_handler: ZulipHandler,
    anonymous_client: Client,
    settings: SettingsWrapper,
) -> None:
    settings.PUBLIC_NAME = "gain.example.org"
    report = _report()

    response = anonymous_client.post(
        CLIENT_ERRORS, report, content_type="application/json")

    assert response.status_code == 204
    assert response.content == b""
    assert len(zulip_server.posts) == 1
    post = zulip_server.posts[0]
    assert post["topic"] == "gain.example.org web_ui"
    for value in (*report.values(), version("gain-core")):
        assert value in post["content"]


def _post_times(count: int, client: Client, ip: str) -> list[int]:
    """Post ``count`` valid reports and return the status of each one."""
    return [
        client.post(
            CLIENT_ERRORS, _report(), content_type="application/json",
            REMOTE_ADDR=ip,
        ).status_code
        for _ in range(count)
    ]


def test_an_anonymous_caller_gets_three_reports_a_minute_for_each_ip(
    anonymous_client: Client,
) -> None:
    statuses = _post_times(4, anonymous_client, "192.0.2.1")
    other_ip = _post_times(1, anonymous_client, "192.0.2.2")

    assert statuses == [204, 204, 204, 429]
    assert other_ip == [204]


def test_a_user_gets_twenty_reports_a_minute(
    user_client: Client,
    admin_client: Client,
) -> None:
    statuses = _post_times(21, user_client, "192.0.2.1")
    other_user = _post_times(1, admin_client, "192.0.2.1")

    assert statuses == [204] * 20 + [429]
    assert other_user == [204]


def test_a_user_does_not_spend_the_anonymous_reports_of_the_same_ip(
    user_client: Client,
    anonymous_client: Client,
) -> None:
    _post_times(4, user_client, "192.0.2.1")

    assert _post_times(3, anonymous_client, "192.0.2.1") == [204] * 3


def test_an_anonymous_report_saves_no_session(
    anonymous_client: Client,
) -> None:
    before = Session.objects.count()

    response = anonymous_client.post(
        CLIENT_ERRORS, _report(), content_type="application/json")

    assert response.status_code == 204
    assert Session.objects.count() == before


def test_a_logged_in_report_needs_a_csrf_token() -> None:
    client = Client(enforce_csrf_checks=True)
    assert client.login(username="user@example.com", password="secret")

    response = client.post(
        CLIENT_ERRORS, _report(), content_type="application/json")

    assert response.status_code == 403


def test_client_text_stays_out_of_the_heading_and_inside_the_fence(
    zulip_server: _CaptureServer,
    live_zulip_handler: ZulipHandler,
    anonymous_client: Client,
    settings: SettingsWrapper,
) -> None:
    settings.PUBLIC_NAME = "gain.example.org"
    report = _report(message="@**all**", stack="a\n```\n````\n@**all**")

    anonymous_client.post(
        CLIENT_ERRORS, report, content_type="application/json")

    content = zulip_server.posts[0]["content"]
    assert content.splitlines()[0] == (
        f"**ERROR gain.example.org web_ui {WEB_UI_LOGGER}: web_ui error**"
    )
    assert re.findall(r"`{3,}", content) == ["````", "````"]
    assert "stack: a\n  '''\n  '''\n  @**all**\n" in content
    assert content.splitlines()[2] == "````"
    assert content.splitlines()[-1] == "````"


@pytest.mark.parametrize("stack", [
    pytest.param("`" * 5120, id="backticks"),
    pytest.param("```a" * 1280, id="many-backtick-runs"),
    pytest.param("x" * 5120, id="text"),
    pytest.param("x\n" * 2560, id="many-lines"),
])
def test_a_report_at_the_caps_fits_in_one_message(
    zulip_server: _CaptureServer,
    live_zulip_handler: ZulipHandler,
    anonymous_client: Client,
    stack: str,
) -> None:
    report = {
        **{field: field.ljust(cap, "x") for field, cap in CAPS.items()},
        "stack": stack,
    }

    anonymous_client.post(
        CLIENT_ERRORS, report, content_type="application/json")

    content = zulip_server.posts[0]["content"]
    assert report["name"] in content
    assert report["message"] in content
    assert "... (cut" not in content


def test_the_record_holds_no_query_fragment_or_credentials(
    anonymous_client: Client,
    caplog: pytest.LogCaptureFixture,
) -> None:
    report = _report(
        url="https://gain.example.org/jobs?token=q-secret#f-secret",
        stack="at https://alice:p-secret@cdn.example.org/main.js?sig=s-secret",
    )

    anonymous_client.post(
        CLIENT_ERRORS, report, content_type="application/json")

    [message] = _web_ui_messages(caplog)
    assert "https://gain.example.org/jobs\n" in message
    assert "https://cdn.example.org/main.js" in message
    assert "secret" not in message
    assert "alice" not in message


@pytest.mark.parametrize("field", ["name", "message", "userAgent"])
def test_each_other_field_loses_the_credentials_of_a_url(
    anonymous_client: Client,
    caplog: pytest.LogCaptureFixture,
    field: str,
) -> None:
    text = "at https://alice:p-secret@cdn.example.org/main.js?sig=s-secret"

    anonymous_client.post(
        CLIENT_ERRORS, _report(**{field: text}),
        content_type="application/json")

    [message] = _web_ui_messages(caplog)
    assert f"{field}: at https://cdn.example.org/main.js\n" in message


def test_a_relative_url_loses_its_query_and_fragment(
    anonymous_client: Client,
    caplog: pytest.LogCaptureFixture,
) -> None:
    report = _report(url="/jobs#f-secret?token=q-secret")

    anonymous_client.post(
        CLIENT_ERRORS, report, content_type="application/json")

    [message] = _web_ui_messages(caplog)
    assert "url: /jobs\n" in message
    assert "secret" not in message


def test_client_text_forges_no_line_of_the_log(
    anonymous_client: Client,
    caplog: pytest.LogCaptureFixture,
) -> None:
    forged = "x\r\nERROR\tforged\x1b[2J\x7f\x85\u2028stack: forged"
    report = dict.fromkeys(CAPS, forged)

    anonymous_client.post(
        CLIENT_ERRORS, report, content_type="application/json")

    [message] = _web_ui_messages(caplog)
    one_line = (
        "x\u240d\u240aERROR\u2409forged\u241b[2J\u2421"
        "\ufffd\ufffdstack: forged"
    )
    assert message.split("\n")[2:] == [
        f"name: {one_line}",
        f"message: {one_line}",
        f"url: {one_line}",
        f"userAgent: {one_line}",
        "stack: x\u240d",
        "  ERROR\tforged\u241b[2J\u2421\ufffd\ufffdstack: forged",
    ]


@pytest.mark.parametrize("length", ["", "many"])
def test_a_report_with_no_declared_length_is_refused(
    anonymous_client: Client,
    caplog: pytest.LogCaptureFixture,
    length: str,
) -> None:
    response = anonymous_client.post(
        CLIENT_ERRORS, _report(), content_type="application/json",
        CONTENT_LENGTH=length)

    assert response.status_code == 400
    assert "must declare a length" in response.json()["error"]
    assert _web_ui_messages(caplog) == []


def _web_ui_messages(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        record.getMessage() for record in caplog.records
        if record.name == WEB_UI_LOGGER
    ]


@pytest.mark.parametrize("report", [
    pytest.param(
        {field: "é" * cap for field, cap in CAPS.items()}, id="at-the-caps"),
    pytest.param(dict.fromkeys(CAPS, ""), id="empty"),
])
def test_a_report_within_the_limits_is_accepted(
    anonymous_client: Client,
    report: dict[str, str],
) -> None:
    response = anonymous_client.post(
        CLIENT_ERRORS, report, content_type="application/json")

    assert response.status_code == 204


@pytest.mark.parametrize("body", [
    pytest.param(json.dumps(_report(extra="x")), id="unknown-field"),
    *(
        pytest.param(
            json.dumps({k: v for k, v in _report().items() if k != field}),
            id=f"no-{field}")
        for field in CAPS
    ),
    *(
        pytest.param(
            json.dumps(_report(**{field: "a" * (cap + 1)})),
            id=f"long-{field}")
        for field, cap in CAPS.items()
    ),
    *(
        pytest.param(
            json.dumps(_report(**{field: "a" * cap + " "})),
            id=f"space-after-long-{field}")
        for field, cap in CAPS.items()
    ),
    pytest.param(json.dumps(_report()) + " " * 65536, id="padded-body"),
    pytest.param("[]", id="no-object"),
    pytest.param("[" * 60000, id="deep-nesting"),
    pytest.param(
        json.dumps(_report())[:-1]
        + ', "extra": ' + "[" * 30000 + "]" * 30000 + "}",
        id="deep-unknown-field"),
])
def test_a_refused_report_logs_nothing(
    anonymous_client: Client,
    caplog: pytest.LogCaptureFixture,
    body: str,
) -> None:
    response = anonymous_client.post(
        CLIENT_ERRORS, body, content_type="application/json")

    assert response.status_code == 400
    assert _web_ui_messages(caplog) == []
