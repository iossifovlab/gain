"""The normalized resource config of the mixin is memoized (gain#1059).

``ResourceConfigValidationMixin.validate_and_normalize_schema`` runs the
resource config model of a class and memoizes the normalized document per
resource, class and config object.  ``test_resource_config_model_memo.py``
proves the memo on a liftover chain: one validation for one config object,
a detached copy for each caller, a new validation for a new config object
and for a refused one.  The tests here state the rest of its claims.  Each
test counts the calls of the model validation, which a memo hit skips.
"""
from __future__ import annotations

import gc
import pathlib
import weakref
from collections.abc import Generator
from typing import Any, ClassVar
from unittest.mock import MagicMock

import pytest
import pytest_mock
from gain.genomic_resources.genomic_scores import PositionScore
from gain.genomic_resources.repository import GenomicResource
from gain.genomic_resources.resource_config_model import ResourceConfigModel
from gain.genomic_resources.resource_implementation import (
    CONFIG_VALIDATOR_CACHE,
    ResourceConfigValidationMixin,
)
from gain.genomic_resources.testing.builders import a_grr
from gain.genomic_resources.testing.table_score_builder import (
    PositionScoreBuilder,
    a_position_score,
)
from pydantic import BaseModel, create_model

from .conftest import RunInThreads

#: Two threads is the whole hazard: one memo entry, two callers.
WORKERS = 2


@pytest.fixture(autouse=True)
def _forget_memoized_documents() -> Generator[None, None, None]:
    """Leave no memoized document of this module's behind for the next test.

    The memo is process-wide, so without this a document normalized while
    one of the tests below had patched a model would answer for a later
    test.
    """
    yield
    CONFIG_VALIDATOR_CACHE.clear()


def _a_one_off_implementation(
    model: type[BaseModel] | None = None,
) -> type[ResourceConfigValidationMixin]:
    """Return an implementation type nothing has normalized a config for.

    A class made here is new every call, so a test using one starts from an
    empty memo whatever ran before it -- which is what makes counting the
    model validations meaningful.

    ``model`` is for the tests that need two types to disagree about one
    config.  It defaults to a model of one string field, ``id``.
    """
    config_model = (
        create_model("OneOffConfig", __base__=ResourceConfigModel, id=str)
        if model is None else model)

    class OneOffImplementation(ResourceConfigValidationMixin):
        resource_config_model: ClassVar[type[BaseModel] | None] = (
            config_model)

    return OneOffImplementation


def _count_validations(
    mocker: pytest_mock.MockerFixture,
    implementation: type[ResourceConfigValidationMixin],
) -> MagicMock:
    """Count the calls of the model validation of ``implementation``."""
    model = implementation.resource_config_model
    assert model is not None
    return mocker.patch.object(
        model, "model_validate", wraps=model.model_validate)


def _a_score() -> PositionScoreBuilder:
    """Return the builder of the position scores of this module."""
    return (
        a_position_score()
        .with_score("phastCons", "float")
        .with_data(
            """
            chrom  pos_begin  phastCons
            1      10         0.1
            """,
        )
    )


@pytest.fixture(scope="module")
def any_resource(
    tmp_path_factory: pytest.TempPathFactory,
) -> GenomicResource:
    """Return one real resource for the tests that need any.

    It is the memo KEY, so the tests below share a memo through it -- which
    the autouse fixture above empties between them.
    """
    tmp_path: pathlib.Path = tmp_path_factory.mktemp("validator_cache")
    return _a_score().build_resource(tmp_path)


def test_two_resources_with_equal_configs_do_not_evict_each_other(
    mocker: pytest_mock.MockerFixture,
    tmp_path: pathlib.Path,
) -> None:
    """The resource is in the key so that a repository does not thrash.

    Two resources of one type with byte-identical configs is the ordinary
    case in a GRR, and a scan alternates between resources.  Keyed by type
    alone the memo would hold one slot per type and every alternation would
    miss, which is why the entry hangs off the resource -- and, since the
    keys are weak, why it also lets go.

    What the key does NOT have to buy is each resource's own
    ``config["id"]``: ``GenomicScore.__init__`` writes that on its own copy
    and after normalization, so no keying scheme could get it wrong.  The
    two resources here are built with equal configs anyway, because that is
    the case a content-keyed memo would merge and this one must not.

    A one-off implementation with the model of ``PositionScore``, so that no
    earlier test can have filled the memo for this type.
    """
    repo = (
        a_grr()
        .with_resource("alpha", _a_score())
        .with_resource("beta", _a_score())
        .build_repo(tmp_path)
    )
    alpha = repo.get_resource("alpha")
    beta = repo.get_resource("beta")
    assert alpha.get_config() == beta.get_config()
    implementation = _a_one_off_implementation(
        PositionScore.resource_config_model)
    validations = _count_validations(mocker, implementation)

    for resource in (alpha, beta, alpha, beta):
        implementation.validate_and_normalize_schema(
            resource.get_config(), resource)

    # Two, not four: the second pass over each resource is answered from the
    # entry the first pass left, which the other resource has not displaced.
    assert validations.call_count == 2
    assert PositionScore(alpha).config["id"] == "alpha"
    assert PositionScore(beta).config["id"] == "beta"


def test_one_config_object_is_normalized_once_per_implementation(
    mocker: pytest_mock.MockerFixture,
    any_resource: GenomicResource,
) -> None:
    """The implementation type is part of the key, not just the config.

    The same document means different things to different models -- here
    one a permissive model accepts and a stricter one refuses -- so a memo
    that forgot the type would hand the second type the first's answer and
    turn a refusal into an acceptance.
    """
    permissive = _a_one_off_implementation(create_model(
        "PermissiveConfig", __base__=ResourceConfigModel, id=str, mode=str))
    strict = _a_one_off_implementation()
    permissive_validations = _count_validations(mocker, permissive)
    strict_validations = _count_validations(mocker, strict)
    config = {"id": "shared", "mode": "alleles"}

    normalized = permissive.validate_and_normalize_schema(
        config, any_resource)
    with pytest.raises(ValueError, match="Invalid configuration"):
        strict.validate_and_normalize_schema(config, any_resource)

    assert normalized == {"id": "shared", "mode": "alleles"}
    assert permissive_validations.call_count == 1
    assert strict_validations.call_count == 1


def test_clearing_the_cache_forgets_memoized_documents(
    mocker: pytest_mock.MockerFixture,
    any_resource: GenomicResource,
) -> None:
    """``clear()`` forgets memoized documents.

    A document normalized while a model was patched would otherwise outlive
    the patch and be handed to a later test, which is exactly the poisoning
    the autouse fixture above exists to prevent.
    """
    implementation = _a_one_off_implementation()
    config = {"id": "memoized"}
    implementation.validate_and_normalize_schema(config, any_resource)
    validations = _count_validations(mocker, implementation)

    CONFIG_VALIDATOR_CACHE.clear()
    normalized = implementation.validate_and_normalize_schema(
        config, any_resource)

    assert normalized == {"id": "memoized"}
    assert validations.call_count == 1


def test_a_memoized_document_does_not_keep_its_resource_alive(
    any_resource: GenomicResource,
) -> None:
    """The memo outlives nothing.

    A GRR walk constructs an implementation per resource, so an entry that
    held its resource strongly would hold every resource of a repository for
    the life of the process.  The keys are weak.

    The resource is built here rather than taken from a repository on
    purpose: a repository caches the resources it hands out, so one obtained
    through it is alive whatever the memo does, and the assertion below would
    pass for the wrong reason.  Only the protocol is borrowed.
    """
    implementation = _a_one_off_implementation()

    def normalize_a_throwaway_resource() -> weakref.ref[GenomicResource]:
        resource = GenomicResource(
            "throwaway", (0,), any_resource.proto, {"id": "x"})
        implementation.validate_and_normalize_schema(
            resource.get_config(), resource)
        return weakref.ref(resource)

    reference = normalize_a_throwaway_resource()
    gc.collect()

    assert reference() is None


def test_two_threads_hitting_one_memo_each_get_their_own_document(
    run_in_threads: RunInThreads,
    any_resource: GenomicResource,
) -> None:
    """One memo entry, two callers, two documents.

    The entry is shared between threads and needs no lock, because what
    leaves it is always a copy.  A memo that returned its own document would
    hand both threads one object, and whichever wrote ``config["id"]`` last
    would win.
    """
    implementation = _a_one_off_implementation()
    config = {"id": "shared"}
    # Warm on this thread, so both workers certainly hit the entry rather
    # than possibly racing to fill it separately.
    implementation.validate_and_normalize_schema(config, any_resource)

    def normalize() -> dict[str, Any]:
        return implementation.validate_and_normalize_schema(
            config, any_resource)

    results, errors = run_in_threads(normalize, threads_count=WORKERS)

    assert not errors
    assert results == [{"id": "shared"}, {"id": "shared"}]
    assert results[0] is not results[1]
