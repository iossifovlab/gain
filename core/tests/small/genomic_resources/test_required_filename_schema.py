"""The ``filename`` key every file-backed resource type requires (gain#1613).

Five resource types read their ``filename`` unconditionally, so the resource
config model of each one requires it, from the shared ``RequiredFilename``
model.  One table here
proves the refusal for all five at their public construction seam.
"""
from collections.abc import Callable
from typing import Any

import pytest
from gain.gene_scores.gene_scores import build_gene_score_from_resource
from gain.genomic_resources.gene_models.gene_models_factory import (
    build_gene_models_from_resource,
)
from gain.genomic_resources.genomic_scores import build_score_from_resource
from gain.genomic_resources.liftover_chain import (
    build_liftover_chain_from_resource,
)
from gain.genomic_resources.reference_genome import (
    build_reference_genome_from_resource,
)
from gain.genomic_resources.repository_ids import GR_CONF_FILE_NAME
from gain.genomic_resources.resource_errors import MalformedResourceError
from gain.genomic_resources.testing import build_inmemory_test_repository

from .conftest import captured_warnings

#: A resource id distinctive enough that finding it in a refusal means
#: something (a single-resource fixture would give it an EMPTY id).
A_RESOURCE_GROUP, A_RESOURCE_NAME = "resources", "no_filename"
A_RESOURCE_ID = f"{A_RESOURCE_GROUP}/{A_RESOURCE_NAME}"

#: What a resource config model reports for a top-level ``filename`` that is
#: missing (gain#2569).
NO_FILENAME_BY_MODEL = "filename: Field required"

_A_SCORES_BLOCK = (
    "scores:\n"
    "    - id: score\n"
    "      type: float\n"
)


@pytest.mark.parametrize(("config", "build", "expected_errors"), [
    pytest.param(
        "type: genome\n",
        build_reference_genome_from_resource,
        NO_FILENAME_BY_MODEL,
        id="genome"),
    pytest.param(
        "type: liftover_chain\n",
        build_liftover_chain_from_resource,
        NO_FILENAME_BY_MODEL,
        id="liftover_chain"),
    pytest.param(
        "type: gene_models\n",
        build_gene_models_from_resource,
        NO_FILENAME_BY_MODEL,
        id="gene_models"),
    pytest.param(
        "type: gene_score\n" + _A_SCORES_BLOCK,
        build_gene_score_from_resource,
        NO_FILENAME_BY_MODEL,
        id="gene_score"),
    pytest.param(
        "type: position_score\ntable:\n    format: tsv\n"
        + _A_SCORES_BLOCK + "      name: score\n",
        build_score_from_resource,
        "table.filename: Field required",
        id="position_score"),
])
def test_a_resource_without_its_filename_is_refused(
    config: str,
    build: Callable[[Any], object],
    expected_errors: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A config with no ``filename`` is refused at construction, naming the
    resource, and the logged errors name the key and nothing else."""
    resource = build_inmemory_test_repository({
        A_RESOURCE_GROUP: {A_RESOURCE_NAME: {GR_CONF_FILE_NAME: config}},
    }).get_resource(A_RESOURCE_ID)

    with pytest.raises(
            MalformedResourceError,
            match=f"Invalid configuration: {A_RESOURCE_ID}"):
        build(resource)

    # The whole error dict, not a substring of it: the missing filename is
    # the ONLY thing wrong with the config, so the refusal is its doing.
    [message] = captured_warnings(caplog)
    assert message.endswith(f". {expected_errors}")


def test_a_refusal_by_a_model_logs_the_resource_and_its_type(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A refusal logs the resource and its type, then the errors."""
    resource = build_inmemory_test_repository({
        A_RESOURCE_GROUP: {A_RESOURCE_NAME: {
            GR_CONF_FILE_NAME: "type: liftover_chain\n"}},
    }).get_resource(A_RESOURCE_ID)

    with pytest.raises(MalformedResourceError):
        build_liftover_chain_from_resource(resource)

    [message] = captured_warnings(caplog)
    assert message == (
        f"Resource {A_RESOURCE_ID} of type liftover_chain has an invalid "
        f"configuration. {NO_FILENAME_BY_MODEL}")
