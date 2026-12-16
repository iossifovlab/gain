# pylint: disable=W0621,C0116
"""``/api/pipelines/user`` refuses ids that are not an own saved pipeline.

GET and DELETE address saved pipelines only. Any other id -- anything an
anonymous caller sends, a temporary pipeline id, a non-integer -- answers
a JSON 400 on GET and a no-op 204 on DELETE, never a 500 (#1674).
A POST update of an id that resolves to no pipeline of the caller answers
the same JSON 400 as GET and changes nothing (#2251).
"""
import os
import pathlib
import tempfile
from collections.abc import Iterator
from typing import Any

import pytest
from django.conf import settings
from django.core.files.base import ContentFile
from django.db.models import FilePathField
from django.test import Client
from pytest_django.fixtures import SettingsWrapper
from pytest_mock import MockerFixture

from web_annotation.annotation_base_view import AnnotationBaseView
from web_annotation.models import (
    BasePipeline,
    Pipeline,
    TemporaryPipeline,
    User,
)
from web_annotation.pipeline_cache import LRUPipelineCache

NOT_RECOGNIZED = {"reason": "Pipeline name not recognized!"}
INVALID_NAME = {"reason": "Invalid pipeline name!"}
NAME_TOO_LONG = {
    "reason": (
        "Pipeline config path is too long! The limit counts the name "
        "and the storage directory of the account."
    ),
}


def _config_files() -> dict[pathlib.Path, bytes | None]:
    """Map each path under the config storage to its bytes (dirs: None)."""
    root = pathlib.Path(settings.ANNOTATION_CONFIG_STORAGE_DIR)
    return {
        path: path.read_bytes() if path.is_file() else None
        for path in root.rglob("*")
    }


def _post_named_pipeline(client: Client, name: str) -> Any:
    return client.post("/api/pipelines/user", {
        "name": name,
        "config": ContentFile("- position_score: scores/pos1"),
    })


def _save_pipeline(client: Client, name: str | None = None) -> str:
    """Save a pipeline; without a name it is the session's temporary one."""
    data: dict[str, object] = {
        "config": ContentFile("- position_score: scores/pos1"),
    }
    if name is not None:
        data["name"] = name
    response = client.post("/api/pipelines/user", data)
    assert response.status_code == 200
    return str(response.json()["id"])


@pytest.mark.django_db
@pytest.mark.usefixtures("patched_lru_cache")
@pytest.mark.parametrize(("caller", "pipeline_id"), [
    ("anonymous", "999999"),
    ("anonymous", "foo"),
    ("user", "foo"),
])
def test_get_of_an_unresolvable_id_is_refused(
    clients: dict[str, Client],
    caller: str,
    pipeline_id: str,
) -> None:
    response = clients[caller].get(f"/api/pipelines/user?id={pipeline_id}")

    assert response.status_code == 400
    assert response.json() == NOT_RECOGNIZED


@pytest.mark.django_db
@pytest.mark.usefixtures("patched_lru_cache")
@pytest.mark.parametrize("caller", ["anonymous", "user"])
def test_get_of_own_temporary_id_is_refused(
    clients: dict[str, Client],
    caller: str,
) -> None:
    client = clients[caller]
    temporary_id = _save_pipeline(client)

    response = client.get(f"/api/pipelines/user?id={temporary_id}")

    assert response.status_code == 400
    assert response.json() == NOT_RECOGNIZED


@pytest.mark.django_db
@pytest.mark.usefixtures("patched_lru_cache")
def test_get_of_another_users_saved_pipeline_is_refused(
    admin_client: Client,
    user_client: Client,
) -> None:
    admins_pipeline_id = _save_pipeline(admin_client, "admins_pipeline")

    response = user_client.get(
        f"/api/pipelines/user?id={admins_pipeline_id}")

    assert response.status_code == 400
    assert response.json() == NOT_RECOGNIZED


@pytest.mark.django_db
@pytest.mark.usefixtures("patched_lru_cache")
@pytest.mark.parametrize(("caller", "pipeline_id"), [
    ("anonymous", "999999"),
    ("anonymous", "foo"),
    ("user", "999999"),
    ("user", "foo"),
])
def test_delete_of_an_unresolvable_id_is_a_no_op(
    clients: dict[str, Client],
    caller: str,
    pipeline_id: str,
) -> None:
    response = clients[caller].delete(
        f"/api/pipelines/user?id={pipeline_id}")

    assert response.status_code == 204


@pytest.mark.django_db
@pytest.mark.parametrize("caller", ["anonymous", "user"])
def test_delete_of_own_temporary_id_keeps_the_temporary_pipeline(
    clients: dict[str, Client],
    patched_lru_cache: LRUPipelineCache,
    caller: str,
) -> None:
    client = clients[caller]
    temporary_id = _save_pipeline(client)

    response = client.delete(f"/api/pipelines/user?id={temporary_id}")

    assert response.status_code == 204
    assert TemporaryPipeline.objects.filter(session_id=temporary_id).exists()
    assert patched_lru_cache.has_pipeline(temporary_id) is True


@pytest.mark.django_db
def test_delete_of_another_users_saved_pipeline_keeps_it(
    admin_client: Client,
    user_client: Client,
    patched_lru_cache: LRUPipelineCache,
) -> None:
    admins_pipeline_id = _save_pipeline(admin_client, "admins_pipeline")

    response = user_client.delete(
        f"/api/pipelines/user?id={admins_pipeline_id}")

    assert response.status_code == 204
    assert Pipeline.objects.filter(pk=int(admins_pipeline_id)).exists()
    assert patched_lru_cache.has_pipeline(admins_pipeline_id) is True


@pytest.mark.django_db
@pytest.mark.usefixtures("patched_lru_cache")
@pytest.mark.parametrize(
    "name", ["../x", "a\\b", "a\x00b", "..", ".hidden"],
)
def test_create_with_an_unsafe_name_is_refused(
    clients: dict[str, Client],
    name: str,
) -> None:
    before = _config_files()

    response = _post_named_pipeline(clients["user"], name)

    assert response.status_code == 400
    assert response.json() == INVALID_NAME
    assert _config_files() == before
    assert not Pipeline.objects.filter(name=name).exists()


@pytest.mark.django_db
@pytest.mark.usefixtures("patched_lru_cache")
def test_create_with_an_absolute_name_is_refused(
    clients: dict[str, Client],
) -> None:
    target = pathlib.Path(settings.DATA_STORAGE_DIR, "outside")

    response = _post_named_pipeline(clients["user"], str(target))

    assert response.status_code == 400
    assert response.json() == INVALID_NAME
    assert not target.with_suffix(".yaml").exists()
    assert not Pipeline.objects.filter(name=str(target)).exists()


@pytest.mark.django_db
@pytest.mark.usefixtures("patched_lru_cache")
@pytest.mark.parametrize("name", ["v1..2", "my pipeline"])
def test_create_with_a_safe_name_saves_the_pipeline(
    clients: dict[str, Client],
    name: str,
) -> None:
    response = _post_named_pipeline(clients["user"], name)

    assert response.status_code == 200
    assert pathlib.Path(
        settings.ANNOTATION_CONFIG_STORAGE_DIR,
        "user@example.com",
        f"{name}.yaml",
    ).is_file()


@pytest.mark.django_db
@pytest.mark.usefixtures("patched_lru_cache")
def test_create_refuses_a_path_outside_the_user_directory(
    clients: dict[str, Client],
    mocker: MockerFixture,
) -> None:
    mocker.patch(
        "web_annotation.pipelines.views.pipeline_name_error",
        return_value=None,
    )

    response = _post_named_pipeline(clients["user"], "../x")

    assert response.status_code == 400
    assert response.json() == INVALID_NAME
    assert not pathlib.Path(
        settings.ANNOTATION_CONFIG_STORAGE_DIR, "x.yaml",
    ).exists()
    assert not Pipeline.objects.filter(name="../x").exists()


@pytest.mark.django_db
@pytest.mark.usefixtures("patched_lru_cache")
def test_create_checks_the_name_before_the_existing_name_query(
    clients: dict[str, Client],
) -> None:
    owner = User.objects.get(email="user@example.com")
    Pipeline.objects.create(
        name="../x", config_path="unused.yaml", owner=owner)

    response = _post_named_pipeline(clients["user"], "../x")

    assert response.status_code == 400
    assert response.json() == INVALID_NAME


@pytest.mark.django_db
@pytest.mark.usefixtures("patched_lru_cache")
def test_create_refuses_a_nul_name_past_the_name_check(
    clients: dict[str, Client],
    mocker: MockerFixture,
) -> None:
    mocker.patch(
        "web_annotation.pipelines.views.pipeline_name_error",
        return_value=None,
    )
    before = _config_files()

    response = _post_named_pipeline(clients["user"], "a\x00b")

    assert response.status_code == 400
    assert response.json() == INVALID_NAME
    assert _config_files() == before


@pytest.mark.django_db
@pytest.mark.usefixtures("patched_lru_cache")
def test_update_of_a_saved_pipeline_with_a_legacy_name_succeeds(
    clients: dict[str, Client],
) -> None:
    client = clients["user"]
    owner = User.objects.get(email="user@example.com")
    user_dir = pathlib.Path(
        settings.ANNOTATION_CONFIG_STORAGE_DIR, owner.identifier)
    user_dir.mkdir(parents=True, exist_ok=True)
    config_path = user_dir / ".draft.yaml"
    config_path.write_text("- position_score: scores/pos1")
    legacy = Pipeline.objects.create(
        name=".draft", config_path=str(config_path), owner=owner)

    response = client.post("/api/pipelines/user", {
        "id": str(legacy.pk),
        "name": ".draft",
        "config": ContentFile("- position_score: scores/pos2"),
    })

    assert response.status_code == 200
    assert config_path.read_text() == "- position_score: scores/pos2"


def _update_id(
    clients: dict[str, Client], caller: str, target: str,
) -> str:
    """Build the update id of one refusal case of ``POST`` (#2251)."""
    client = clients[caller]
    if target == "own session, row gone":
        session_id = _save_pipeline(client)
        TemporaryPipeline.objects.filter(session_id=session_id).delete()
        return session_id
    if target == "another user's pipeline":
        return _save_pipeline(clients["admin"], "admins_pipeline")
    assert target == "no such pipeline"
    return "999999"


@pytest.mark.django_db
@pytest.mark.usefixtures("patched_lru_cache")
@pytest.mark.parametrize(("caller", "target"), [
    ("anonymous", "own session, row gone"),
    ("user", "own session, row gone"),
    ("user", "no such pipeline"),
    ("user", "another user's pipeline"),
])
def test_update_of_an_unresolvable_id_is_refused(
    clients: dict[str, Client],
    mocker: MockerFixture,
    caller: str,
    target: str,
) -> None:
    client = clients[caller]
    pipeline_id = _update_id(clients, caller, target)
    session_id = client.session.session_key
    files_before = _config_files()
    pipelines_before = Pipeline.objects.count()
    put_pipeline = mocker.patch.object(AnnotationBaseView, "put_pipeline")

    response = client.post("/api/pipelines/user", {
        "id": pipeline_id,
        "config": ContentFile("- position_score: scores/pos2"),
    })

    assert response.status_code == 400
    assert response.json() == NOT_RECOGNIZED
    assert _config_files() == files_before
    assert not TemporaryPipeline.objects.filter(
        session_id=session_id).exists()
    assert Pipeline.objects.count() == pipelines_before
    put_pipeline.assert_not_called()


@pytest.mark.django_db
@pytest.mark.usefixtures("patched_lru_cache")
@pytest.mark.parametrize("caller", ["anonymous", "user"])
def test_update_of_own_temporary_pipeline_succeeds(
    clients: dict[str, Client],
    caller: str,
) -> None:
    client = clients[caller]
    session_id = _save_pipeline(client)
    config_path = pathlib.Path(
        TemporaryPipeline.objects.get(session_id=session_id).config_path)

    response = client.post("/api/pipelines/user", {
        "id": session_id,
        "config": ContentFile("- position_score: scores/pos2"),
    })

    assert response.status_code == 200
    assert config_path.read_text() == "- position_score: scores/pos2"


def _config_path_limit() -> int:
    field = BasePipeline._meta.get_field("config_path")
    assert isinstance(field, FilePathField)
    assert field.max_length is not None
    return field.max_length


def _owner_dir() -> str:
    owner = User.objects.get(email="user@example.com")
    return os.path.realpath(os.path.join(
        settings.ANNOTATION_CONFIG_STORAGE_DIR, owner.identifier))


@pytest.mark.django_db
@pytest.mark.usefixtures("patched_lru_cache")
def test_create_with_a_config_path_over_the_field_limit_is_refused(
    clients: dict[str, Client],
) -> None:
    owner_dir = _owner_dir()
    limit = _config_path_limit()
    prefix_length = len(os.path.join(owner_dir, ".yaml"))
    name = "p" * max(1, limit + 10 - prefix_length)
    assert len(os.path.join(owner_dir, f"{name}.yaml")) >= limit + 10
    assert len(f"{name}.yaml".encode()) < 255
    files_before = _config_files()
    pipelines_before = Pipeline.objects.count()

    response = _post_named_pipeline(clients["user"], name)

    assert response.status_code == 400
    assert response.json() == NAME_TOO_LONG
    assert _config_files() == files_before
    assert Pipeline.objects.count() == pipelines_before


@pytest.mark.django_db
@pytest.mark.usefixtures("patched_lru_cache")
def test_create_with_a_config_path_of_exactly_the_field_limit_is_saved(
    clients: dict[str, Client],
) -> None:
    owner_dir = _owner_dir()
    limit = _config_path_limit()
    prefix_length = len(os.path.join(owner_dir, ".yaml"))
    name = "p" * (limit - prefix_length)
    config_path = os.path.join(owner_dir, f"{name}.yaml")
    assert len(config_path) == limit

    response = _post_named_pipeline(clients["user"], name)

    assert response.status_code == 200
    assert pathlib.Path(config_path).is_file()


@pytest.mark.django_db
@pytest.mark.usefixtures("patched_lru_cache")
def test_create_with_a_file_name_over_255_bytes_is_refused(
    clients: dict[str, Client],
) -> None:
    name = "é" * 126
    assert len(f"{name}.yaml".encode()) > 255
    files_before = _config_files()
    pipelines_before = Pipeline.objects.count()

    response = _post_named_pipeline(clients["user"], name)

    assert response.status_code == 400
    assert response.json() == NAME_TOO_LONG
    assert _config_files() == files_before
    assert Pipeline.objects.count() == pipelines_before


@pytest.fixture
def short_email_client(
    settings: SettingsWrapper,
) -> Iterator[Client]:
    """Log in a user with a short email, under a short config root.

    The config path of a name of 4-byte characters then fits the field,
    while the file name is over 255 bytes.
    """
    User.objects.create_user("short-user", "a@b.co", "secret")
    client = Client()
    client.login(email="a@b.co", password="secret")
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="") as root:
        settings.ANNOTATION_CONFIG_STORAGE_DIR = root
        yield client


@pytest.mark.django_db
@pytest.mark.usefixtures("patched_lru_cache")
def test_create_with_a_file_name_of_4_byte_characters_over_255_bytes_is_refused(
    short_email_client: Client,
) -> None:
    name = "\U0001F600" * 63
    owner_dir = os.path.realpath(
        os.path.join(settings.ANNOTATION_CONFIG_STORAGE_DIR, "a@b.co"))
    assert len(os.path.join(owner_dir, f"{name}.yaml")) <= (
        _config_path_limit())
    assert len(f"{name}.yaml".encode()) > 255
    files_before = _config_files()
    pipelines_before = Pipeline.objects.count()

    response = _post_named_pipeline(short_email_client, name)

    assert response.status_code == 400
    assert response.json() == NAME_TOO_LONG
    assert _config_files() == files_before
    assert Pipeline.objects.count() == pipelines_before
