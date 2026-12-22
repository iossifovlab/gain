# pylint: disable=W0621,C0114,C0116
"""A request body of the wrong shape is a 400, not an AssertionError.

These views used to open with ``assert isinstance(request.data, ...)``, so a
syntactically valid body that parsed to the wrong type -- a JSON array or
scalar on a JSON-object endpoint -- raised ``AssertionError``: an unhandled
500 on an anonymous endpoint (iossifovlab/gain#1650).
"""
from typing import Any, NoReturn

import pytest
from django.forms.models import model_to_dict
from django.test import Client

from web_annotation import views as web_annotation_views
from web_annotation.messages import (
    DAE_INDEL_NOT_SUPPORTED,
    INVALID_ANNOTATABLE,
    INVALID_LOGIN_CREDENTIALS,
)
from web_annotation.models import AlleleQuery, User, UserQuota
from web_annotation.single_allele_annotation import (
    views as single_allele_views,
)

SINGLE_ALLELE_URL = "/api/single_allele/annotate"
ALLELE_NOTE_URL = "/api/single_allele/note"
LOAD_PIPELINE_URL = "/api/pipelines/load"
VALIDATE_COLUMNS_URL = "/api/jobs/validate_columns"

#: (url, error key the view's module uses for its 400s)
JSON_OBJECT_ENDPOINTS = [
    ("/api/editor/annotator_config", "error"),
    ("/api/editor/annotator_attributes", "error"),
    ("/api/editor/annotator_yaml", "error"),
    ("/api/editor/annotator_aggregators", "error"),
    (LOAD_PIPELINE_URL, "reason"),
    (VALIDATE_COLUMNS_URL, "reason"),
    (SINGLE_ALLELE_URL, "reason"),
    ("/api/login", "error"),
    ("/api/register", "error"),
    ("/api/forgotten_password", "error"),
]

NON_OBJECT_BODIES = ["[]", "3", '"x"', "null"]


@pytest.mark.django_db
@pytest.mark.parametrize("body", NON_OBJECT_BODIES)
@pytest.mark.parametrize(("url", "key"), JSON_OBJECT_ENDPOINTS)
def test_non_object_json_body_is_a_400(
    anonymous_client: Client, url: str, key: str, body: str,
) -> None:
    response = anonymous_client.post(
        url, body, content_type="application/json",
    )

    assert response.status_code == 400
    assert response.json() == {key: "Request body must be a JSON object"}


@pytest.mark.django_db
@pytest.mark.parametrize("body", NON_OBJECT_BODIES)
def test_non_object_json_body_on_the_note_endpoint_is_a_400(
    user_client: Client, body: str,
) -> None:
    response = user_client.post(
        ALLELE_NOTE_URL, body, content_type="application/json",
    )

    assert response.status_code == 400
    assert response.json() == {"reason": "Request body must be a JSON object"}


#: ``validate_columns`` bodies with a field of the wrong type
#: (iossifovlab/gain#2763).
WRONG_TYPE_COLUMN_BODIES: list[dict[str, Any]] = [
    {"file_columns": 1, "column_mapping": {}},
    {"file_columns": "chrom", "column_mapping": {}},
    {"file_columns": {"a": 1}, "column_mapping": {}},
    {"file_columns": ["chrom", "pos"], "column_mapping": 1},
    {"file_columns": ["chrom", "pos"], "column_mapping": None},
    {"file_columns": ["chrom", "pos"],
     "column_mapping": {"col_chrom": ["a"]}},
    {"file_columns": ["chrom", "pos"],
     "column_mapping": {"col_chrom": {"a": 1}}},
]


@pytest.mark.django_db
@pytest.mark.parametrize("body", WRONG_TYPE_COLUMN_BODIES)
def test_validate_columns_with_a_wrong_type_is_a_400(
    anonymous_client: Client, body: dict[str, Any],
) -> None:
    response = anonymous_client.post(
        VALIDATE_COLUMNS_URL, body, content_type="application/json",
    )

    assert response.status_code == 400
    assert isinstance(response.json()["reason"], str)


NO_FILE_HEADER = "File header must be provided for column validation!"

#: ``validate_columns`` bodies that an earlier check answers with a 200, so
#: a later field of the wrong type is not reached.
EARLIER_CHECK_BODIES: list[tuple[dict[str, Any], str]] = [
    ({"column_mapping": 1}, NO_FILE_HEADER),
    ({"file_columns": [], "column_mapping": 1}, NO_FILE_HEADER),
    ({"file_columns": None, "column_mapping": 1}, NO_FILE_HEADER),
    ({"file_columns": 0, "column_mapping": 1}, NO_FILE_HEADER),
    ({"file_columns": ["chrom", "pos"],
      "column_mapping": {"col_special": ["a"]}},
     "Invalid column specification!"),
    ({"file_columns": ["chrom", "pos"],
      "column_mapping": {"col_chrom": ["a"], "col_special": "pos"}},
     "Invalid column specification!"),
]


@pytest.mark.django_db
@pytest.mark.parametrize(("body", "errors"), EARLIER_CHECK_BODIES)
def test_validate_columns_answers_the_earlier_check_first(
    anonymous_client: Client, body: dict[str, Any], errors: str,
) -> None:
    response = anonymous_client.post(
        VALIDATE_COLUMNS_URL, body, content_type="application/json",
    )

    assert response.status_code == 200
    assert response.json() == {"annotatable": "", "errors": errors}


@pytest.mark.django_db
def test_validate_columns_without_a_mapping_uses_the_file_columns(
    anonymous_client: Client,
) -> None:
    response = anonymous_client.post(
        VALIDATE_COLUMNS_URL, {"file_columns": ["chrom", "pos"]},
        content_type="application/json",
    )

    assert response.status_code == 200
    assert response.json() == {"annotatable": "Position", "errors": ""}


@pytest.mark.django_db
@pytest.mark.parametrize("pipeline_id", [["a"], {"a": 1}, 5, True])
def test_load_pipeline_with_a_non_string_id_is_a_400(
    anonymous_client: Client, pipeline_id: object,
) -> None:
    response = anonymous_client.post(
        LOAD_PIPELINE_URL, {"id": pipeline_id},
        content_type="application/json",
    )

    assert response.status_code == 400
    assert response.json() == {"reason": "Invalid pipeline provided!"}


@pytest.mark.django_db
@pytest.mark.parametrize(
    "body", [{}, {"id": None}, {"id": 0}, {"id": []}, {"id": {}}])
def test_load_pipeline_with_a_falsy_id_reports_it_as_not_provided(
    anonymous_client: Client, body: dict[str, Any],
) -> None:
    response = anonymous_client.post(
        LOAD_PIPELINE_URL, body, content_type="application/json",
    )

    assert response.status_code == 400
    assert response.json() == {"reason": "Pipeline ID not provided!"}


#: A JSON value of each non-string kind (iossifovlab/gain#2200).
NON_STRING_VALUES = [None, 3, ["user@example.com"], {"a": "b"}]


@pytest.mark.django_db
@pytest.mark.parametrize("value", NON_STRING_VALUES)
@pytest.mark.parametrize("field", ["email", "password"])
def test_login_with_a_non_string_field_is_a_400(
    anonymous_client: Client, monkeypatch: pytest.MonkeyPatch,
    field: str, value: object,
) -> None:
    calls: list[dict[str, Any]] = []

    def spy_authenticate(*args: Any, **kwargs: Any) -> None:
        calls.append(kwargs)

    monkeypatch.setattr(
        web_annotation_views, "authenticate", spy_authenticate)
    body: dict[str, object] = {
        "email": "user@example.com", "password": "secret"}
    body[field] = value

    response = anonymous_client.post(
        "/api/login", body, content_type="application/json",
    )

    assert response.status_code == 400
    error = response.json()["error"]
    assert isinstance(error, str)
    assert field in error
    assert error != INVALID_LOGIN_CREDENTIALS
    assert not calls


@pytest.mark.django_db
@pytest.mark.parametrize("value", NON_STRING_VALUES)
@pytest.mark.parametrize("field", ["email", "password"])
def test_register_with_a_non_string_field_is_a_400(
    anonymous_client: Client, field: str, value: object,
) -> None:
    body: dict[str, object] = {
        "email": "new-user@example.com", "password": "secret"}
    body[field] = value
    users_before = User.objects.count()

    response = anonymous_client.post(
        "/api/register", body, content_type="application/json",
    )

    assert response.status_code == 400
    error = response.json()["error"]
    assert isinstance(error, str)
    assert field in error
    assert User.objects.count() == users_before


#: Views that read ``request.data`` as multipart form data; a JSON body
#: parses to a ``dict``, not a ``QueryDict``.
MULTIPART_ENDPOINTS = [
    "/api/jobs/preview",
    "/api/pipelines/user",
]


@pytest.mark.django_db
@pytest.mark.parametrize("url", MULTIPART_ENDPOINTS)
def test_json_body_on_a_multipart_endpoint_is_a_400(
    anonymous_client: Client, url: str,
) -> None:
    response = anonymous_client.post(
        url, '{"a": 1}', content_type="application/json",
    )

    assert response.status_code == 400
    assert response.json() == {"reason": "Invalid content type!"}


#: ``annotatable`` values the single-allele view refuses with a 400. An
#: object goes to ``build_annotatable_from_dict``, which picks its converter
#: by the object's keys -- so every shape it recognises is reachable here.
#: The rows cover a wrongly-typed field per shape, and the values that
#: type-check but name no real place: a position below 1, a span ending
#: before it begins.
INVALID_ANNOTATABLES = [
    3,
    [1],
    "chr1:1 C>A",
    None,
    {},
    {"chrom": "chr1", "pos": "x", "ref": "C", "alt": "A"},
    {"chrom": "chr1", "pos": None, "ref": "C", "alt": "A"},
    {"chrom": "chr1", "pos": 1, "ref": 3, "alt": "A"},
    {"chrom": "chr1", "pos": 1, "ref": "C", "alt": None},
    {"vcf_like": 3},
    {"location": 3, "variant": "sub(A->C)"},
    {"location": "chr1:100", "variant": 3},
    {"location": "chr1:100", "variant": "garbage"},
    {"chrom": "chr1", "pos": 1, "variant": "garbage"},
    {"location": "chr1:100", "variant": "del(x)"},
    {"chrom": "chr1", "pos": 1, "variant": "ins(ac)"},
    # An ins/del variant does not excuse a malformed location or position.
    {"variant": "del(1)"},
    {"chrom": "chr1", "variant": "ins(A)"},
    {"location": 3, "variant": "del(1)"},
    {"location": "chr1", "variant": "del(1)"},
    {"chrom": "chr1", "pos": "abc", "variant": "del(1)"},
    {"chrom": "chr1", "pos": None, "variant": "ins(A)"},
    {"chrom": "chr1", "pos_beg": 1, "pos_end": 2, "cnv_type": 3},
    {"chrom": "chr1", "pos_beg": 10, "pos_end": 5},
    {"chrom": "chr1", "pos_beg": 10, "pos_end": 9},
    {"chrom": "chr1", "pos_beg": 10, "pos_end": 5, "cnv_type": "CNV+"},
    {"chrom": "chr1", "pos": 0},
    {"chrom": "chr1", "pos": -5, "ref": "C", "alt": "A"},
    {"chrom": 3, "pos": 100},
    {"chrom": None, "pos": 100},
    {"chrom": "chr1", "pos": True},
    {"chrom": "chr1", "pos": 1, "ref": "C", "alt": ["A"]},
]


#: Well-formed DAE-style indels: converting one needs a reference genome,
#: which a single-allele request does not name (iossifovlab/gain#1680).
DAE_INDELS = [
    {"location": "chr1:100", "variant": "del(1)"},
    {"chrom": "chr1", "pos": 1, "variant": "ins(AC)"},
]


def _post_annotatable(
    client: Client, annotatable: object,
    pipeline_id: str = "pipeline/test_pipeline",
) -> Any:
    return client.post(
        SINGLE_ALLELE_URL,
        {"pipeline_id": pipeline_id, "annotatable": annotatable},
        content_type="application/json",
    )


@pytest.mark.django_db
@pytest.mark.parametrize("annotatable", INVALID_ANNOTATABLES)
def test_invalid_annotatable_is_a_400(
    anonymous_client: Client, annotatable: object,
) -> None:
    response = _post_annotatable(anonymous_client, annotatable)

    assert response.status_code == 400
    assert response.json() == {"reason": INVALID_ANNOTATABLE}


def test_dae_indel_reason_is_not_the_generic_one() -> None:
    assert DAE_INDEL_NOT_SUPPORTED != INVALID_ANNOTATABLE


@pytest.mark.django_db
@pytest.mark.parametrize("annotatable", DAE_INDELS)
def test_dae_indel_is_refused_as_unsupported(
    anonymous_client: Client, annotatable: object,
) -> None:
    response = _post_annotatable(anonymous_client, annotatable)

    assert response.status_code == 400
    assert response.json() == {"reason": DAE_INDEL_NOT_SUPPORTED}


@pytest.mark.django_db
def test_a_builder_fault_is_not_a_400(
    anonymous_client: Client, monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken_builder(obj: object, ref_genome: object = None) -> NoReturn:
        raise AttributeError("a bug in the builder, not a bad record")

    monkeypatch.setattr(
        single_allele_views, "build_annotatable_from_dict", broken_builder)

    with pytest.raises(AttributeError, match="a bug in the builder"):
        _post_annotatable(
            anonymous_client, {"chrom": "chr1", "pos": 1, "ref": "C",
                               "alt": "A"})


@pytest.mark.django_db
@pytest.mark.parametrize("annotatable", [
    3, {}, {"chrom": "chr1", "pos_beg": 10, "pos_end": 5}, *DAE_INDELS,
])
def test_refused_annotatable_records_no_usage(
    user_client: Client, annotatable: object,
) -> None:
    user = User.objects.get(email="user@example.com")
    quota_before = model_to_dict(UserQuota.get_or_create_for(user=user))

    # No such pipeline: refusing after the pipeline lookup would be a 404.
    response = _post_annotatable(
        user_client, annotatable, pipeline_id="no/such_pipeline",
    )

    assert response.status_code == 400
    assert not AlleleQuery.objects.filter(owner=user).exists()
    assert model_to_dict(UserQuota.get_or_create_for(user=user)) == \
        quota_before
