# pylint: disable=W0621,C0114,C0116,W0212,W0613
import pathlib
import shutil
from collections.abc import Generator

import pytest
import pytest_mock
from django.conf import settings
from django.core.cache import cache
from django.test import Client
from gain.genomic_resources.repository import GenomicResourceRepo
from gain.genomic_resources.repository_factory import (
    build_genomic_resource_repository,
)

from web_annotation.annotation_base_view import GRR_PIPELINES, AnnotationMixin
from web_annotation.models import Job, User
from web_annotation.pipeline_cache import LRUPipelineCache
from web_annotation.pipelines.views import PipelineValidation


@pytest.fixture(autouse=True)
def clean_genomic_context(
    mocker: pytest_mock.MockerFixture,
) -> None:
    mocker.patch(
        "gain.genomic_resources.genomic_context._REGISTERED_CONTEXTS",
        [])


@pytest.fixture(autouse=True)
def clear_throttle_cache() -> None:
    cache.clear()


@pytest.fixture(autouse=True)
def clear_validation_cache() -> None:
    """Forget validation verdicts remembered by an earlier test (gain#833).

    The memo lives on ``PipelineValidation`` for the life of the process, so
    without this a config one test validated is already answered for the
    next -- which would silently vacate every test that expects the endpoint
    to do the work, the shed tests above all.
    """
    PipelineValidation.validation_cache.clear()


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--url",
        dest="url",
        action="store",
        default="http://localhost:21011",
        help="REST API URL",
    )


@pytest.fixture
def test_grr(mocker: pytest_mock.MockFixture) -> GenomicResourceRepo:
    """Genomic resource repository fixture."""
    # A resource added under fixtures/grr is not found by a search_term
    # until .CONTENTS.sqlite3.gz is rebuilt: delete it, then run
    # cli_manifest._create_contents_db over the directory.
    grr_dir = pathlib.Path(__file__).parent / "fixtures" / "grr"
    return build_genomic_resource_repository(
        {
            "id": "test",
            "type": "dir",
            "directory": str(grr_dir),
            # Same id over the same directory as the GRR the settings
            # build, so it has to agree with them on the public url --
            # a protocol cannot be repointed at a second one.
            "public_url": "http://test",
        },
    )


@pytest.fixture
def patched_lru_cache(
    mocker: pytest_mock.MockerFixture,
    test_grr: GenomicResourceRepo,
) -> LRUPipelineCache:
    """Swap the shared view cache for an isolated one over the test GRR."""
    cache = LRUPipelineCache(test_grr, 16)
    mocker.patch(
        "web_annotation.annotation_base_view.AnnotationBaseView.lru_cache",
        new=cache,
    )
    return cache


#: The GRR pipelines of the test GRR that the editor tests read.
EDITOR_PIPELINE_IDS = ("pipeline/test_pipeline", "t4c8/t4c8_pipeline")


@pytest.fixture
def loaded_editor_pipelines() -> None:
    """Build the GRR pipelines of the editor tests, and wait for the builds.

    No editor endpoint waits for a pipeline build (gain#2654): while the
    build runs, ``pipeline_status`` answers ``loading`` and the other editor
    endpoints answer 202. A test of the data of an endpoint uses this
    fixture, so the endpoint finds the pipeline loaded.
    """
    cache = AnnotationMixin.lru_cache
    for pipeline_id in EDITOR_PIPELINE_IDS:
        if not cache.has_pipeline(pipeline_id):
            cache.put_pipeline(
                pipeline_id, GRR_PIPELINES[pipeline_id]["content"])
        cache.get_pipeline(pipeline_id)


@pytest.fixture(autouse=True)
def setup_data_dirs() -> Generator[None, None, None]:
    pathlib.Path(settings.DATA_STORAGE_DIR).mkdir(exist_ok=True)
    pathlib.Path(settings.ANNOTATION_CONFIG_STORAGE_DIR).mkdir(exist_ok=True)
    pathlib.Path(settings.JOB_INPUT_STORAGE_DIR).mkdir(exist_ok=True)
    pathlib.Path(settings.JOB_RESULT_STORAGE_DIR).mkdir(exist_ok=True)
    yield
    shutil.rmtree(settings.DATA_STORAGE_DIR)


@pytest.fixture(autouse=True)
def setup_test_db(
    db: None,
    tmp_path: pathlib.Path,
) -> None:
    user = User.objects.create_user(
        "test-user",
        "user@example.com",
        "secret",
        id=1,
    )
    user.save()
    user_input = tmp_path / "user-input.vcf"
    user_input.write_text("mock vcf data")
    user_config = tmp_path / "user-config.yaml"
    user_config.write_text("mock annotation config")
    user_result = tmp_path / "user-result.vcf"
    user_result.write_text("mock annotated vcf")
    Job(
        input_path=user_input,
        config_path=user_config,
        result_path=user_result,
        owner=user,
        duration=1.0,
        command_line="annotate_vcf mock command line",
        id=1,
        name=1,
        disk_size=10000000,
    ).save()

    admin = User.objects.create_superuser(
        "test-admin",
        "admin@example.com",
        "secret",
        id=2,
    )
    admin.save()
    admin_input = tmp_path / "admin-input.vcf"
    admin_input.write_text("mock vcf data 2")
    admin_config = tmp_path / "admin-config.yaml"
    admin_config.write_text("mock annotation config 2")
    admin_result = tmp_path / "admin-result.vcf"
    admin_result.write_text("mock annotated vcf 2")
    Job(
        input_path=admin_input,
        config_path=admin_config,
        result_path=admin_result,
        owner=admin,
        duration=1.0,
        command_line="annotate_vcf mock command line",
        id=2,
        name=2,
        disk_size=10000000,
    ).save()


@pytest.fixture
def admin_client() -> Client:
    client = Client()
    client.login(email="admin@example.com", password="secret")
    return client


@pytest.fixture
def user_client() -> Client:
    client = Client()
    client.login(email="user@example.com", password="secret")
    return client


@pytest.fixture
def anonymous_client() -> Client:
    return Client()


@pytest.fixture
def clients(
    admin_client: Client,
    user_client: Client,
    anonymous_client: Client,
) -> dict[str, Client]:
    return {
        "admin": admin_client,
        "user": user_client,
        "anonymous": anonymous_client,
    }
