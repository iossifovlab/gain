"""A JSON body that nests too deep is a 400 on every view."""
import io
import json
import logging
import re
from collections.abc import Iterator
from typing import Any
from urllib.parse import urlencode

import pytest
from django.core import mail
from django.test import Client
from django.test.client import MULTIPART_CONTENT
from django.urls import URLPattern, URLResolver, get_resolver
from rest_framework.exceptions import ParseError
from rest_framework.parsers import JSONParser

from web_annotation.jobs.views import ColumnValidation
from web_annotation.models import AlleleQuery, User
from web_annotation.parsers import NESTED_TOO_DEEP, BoundedDepthJSONParser
from web_annotation.views import Login

DEEP_BODY = "[" * 60000

ANONYMOUS_ENDPOINTS = [
    "/api/login",
    "/api/register",
    "/api/forgotten_password",
    "/api/reset_password",
    "/api/pipelines/user",
    "/api/pipelines/validate",
    "/api/pipelines/load",
    "/api/jobs/validate_columns",
    "/api/jobs/preview",
    "/api/single_allele/annotate",
    "/api/editor/annotator_config",
    "/api/editor/annotator_attributes",
    "/api/editor/annotator_yaml",
    "/api/editor/annotator_aggregators",
    "/api/client_errors",
]


def _assert_refused_without_a_traceback(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Check that Django logged the refusal, and no record has a traceback."""
    assert "django.request" in {record.name for record in caplog.records}
    assert [record for record in caplog.records if record.exc_info] == []


@pytest.mark.parametrize("url", ANONYMOUS_ENDPOINTS)
def test_a_deep_body_is_a_400(
    anonymous_client: Client, caplog: pytest.LogCaptureFixture, url: str,
) -> None:
    """A body that the JSON decoder cannot parse is a 400 with no login."""
    caplog.set_level(logging.DEBUG)

    response = anonymous_client.post(
        url, DEEP_BODY, content_type="application/json")

    assert response.status_code == 400
    _assert_refused_without_a_traceback(caplog)


@pytest.mark.parametrize(("method", "url"), [
    ("POST", "/api/single_allele/note"),
    ("PATCH", "/api/user_info"),
])
def test_a_deep_body_of_a_user_is_a_400(
    user_client: Client, caplog: pytest.LogCaptureFixture,
    method: str, url: str,
) -> None:
    """The endpoints that need a login refuse the same body."""
    caplog.set_level(logging.DEBUG)

    response = user_client.generic(
        method, url, DEEP_BODY, content_type="application/json")

    assert response.status_code == 400
    _assert_refused_without_a_traceback(caplog)


def _nested_value(levels: int) -> list[Any]:
    """Build arrays with the given number of levels."""
    value: list[Any] = []
    for _ in range(levels - 1):
        value = [value]
    return value


def test_a_config_value_that_the_renderer_cannot_write_is_a_400(
    anonymous_client: Client, caplog: pytest.LogCaptureFixture,
) -> None:
    """A value that parses, but breaks the indented renderer, is a 400."""
    caplog.set_level(logging.DEBUG)

    response = anonymous_client.post(
        "/api/editor/annotator_config",
        {
            "annotator_type": "position_score_annotator",
            "resource_id": _nested_value(1200),
        },
        content_type="application/json",
        headers={"accept": "application/json; indent=4"},
    )

    assert response.status_code == 400
    assert response.json() == {"detail": NESTED_TOO_DEEP}
    _assert_refused_without_a_traceback(caplog)


@pytest.mark.parametrize("allele", [
    pytest.param(_nested_value(1200), id="deep-allele"),
    pytest.param("chr1:100:A:T", id="known-allele"),
])
def test_a_deep_note_is_a_400(
    user_client: Client, caplog: pytest.LogCaptureFixture, allele: object,
) -> None:
    """A deep note is a 400, also when the allele itself is valid."""
    caplog.set_level(logging.DEBUG)
    AlleleQuery.objects.create(
        allele="chr1:100:A:T",
        owner=User.objects.get(email="user@example.com"))

    response = user_client.post(
        "/api/single_allele/note",
        {"allele": allele, "note": _nested_value(1200)},
        content_type="application/json",
    )

    assert response.status_code == 400
    assert response.json() == {"detail": NESTED_TOO_DEEP}
    _assert_refused_without_a_traceback(caplog)


def _arrays(levels: int) -> str:
    return "[" * levels + "]" * levels


def _objects(levels: int) -> str:
    return '{"a":' * (levels - 1) + "{}" + "}" * (levels - 1)


def _mix(levels: int) -> str:
    """Nest arrays and objects in turn, each with a scalar next to it."""
    body = "1"
    for level in range(levels):
        body = f'{{"a": {body}, "b": 1}}' if level % 2 else f"[1, {body}]"
    return body


def _parse(body: str) -> Any:
    return BoundedDepthJSONParser().parse(io.BytesIO(body.encode()))


@pytest.mark.parametrize("build", [_arrays, _objects, _mix])
def test_the_parser_accepts_100_levels(build: Any) -> None:
    body = build(100)

    assert _parse(body) == json.loads(body)


@pytest.mark.parametrize("build", [_arrays, _objects, _mix])
def test_the_parser_refuses_101_levels(build: Any) -> None:
    with pytest.raises(ParseError, match=NESTED_TOO_DEEP):
        _parse(build(101))


def test_a_bracket_in_a_string_is_no_level() -> None:
    text = "[" * 1000

    assert _parse(json.dumps({"a": text})) == {"a": text}


URLENCODED_CONTENT = "application/x-www-form-urlencoded"


def _post_form(
    client: Client, url: str, fields: dict[str, str], content_type: str,
) -> Any:
    """Post form fields in the encoding that ``content_type`` names."""
    data: Any = fields
    if content_type == URLENCODED_CONTENT:
        data = urlencode(fields)
    return client.post(url, data, content_type=content_type)


def test_forgotten_password_takes_both_form_encodings(
    anonymous_client: Client,
) -> None:
    """The HTML form posts urlencoded fields, which need FormParser."""
    fields = {"email": "user@example.com"}

    multipart, urlencoded = (
        _post_form(
            anonymous_client, "/api/forgotten_password", fields, content_type)
        for content_type in (MULTIPART_CONTENT, URLENCODED_CONTENT)
    )

    assert multipart.status_code == 200
    assert urlencoded.status_code == 200
    assert urlencoded.content == multipart.content
    assert [message.to for message in mail.outbox] == [
        ["user@example.com"]] * 2


def _reset_password(
    client: Client, new_password: str, content_type: str,
) -> Any:
    """Request a reset code and post the reset form with it."""
    mail.outbox.clear()
    client.post("/api/forgotten_password", {"email": "user@example.com"})
    code = re.search(
        r"code=(.*)\n", mail.outbox[0].message().get_payload())
    assert code is not None
    fields = {
        "code": code.group(1),
        "new_password1": new_password,
        "new_password2": new_password,
    }
    return _post_form(client, "/api/reset_password", fields, content_type)


def test_reset_password_takes_both_form_encodings(
    anonymous_client: Client,
) -> None:
    """The reset form changes the password in either encoding."""
    multipart = _reset_password(
        anonymous_client, "newsecret", MULTIPART_CONTENT)
    urlencoded = _reset_password(
        anonymous_client, "newsupersecret", URLENCODED_CONTENT)

    assert multipart.status_code == 302
    assert urlencoded.status_code == 302
    assert urlencoded["Location"] == multipart["Location"]
    assert urlencoded.content == multipart.content
    assert anonymous_client.login(
        email="user@example.com", password="newsupersecret")


def _view_classes(
    patterns: list[URLPattern | URLResolver],
) -> Iterator[type]:
    """Yield the class of each class-based view, included patterns too."""
    for pattern in patterns:
        if isinstance(pattern, URLResolver):
            yield from _view_classes(pattern.url_patterns)
            continue
        view_class = getattr(pattern.callback, "view_class", None) \
            or getattr(pattern.callback, "cls", None)
        if view_class is not None:
            yield view_class


def test_no_view_uses_the_json_parser_of_drf() -> None:
    view_classes = set(_view_classes(get_resolver().url_patterns))

    assert {Login, ColumnValidation} <= view_classes
    assert [
        view_class for view_class in view_classes
        if JSONParser in getattr(view_class, "parser_classes", ())
    ] == []
