"""Compare the cerberus path and the model path of the ported resource kinds.

The port of epic gain#893 moves each resource kind from a cerberus schema to
a pydantic resource config model.  The cerberus schema of a ported kind stays
in the code as the oracle until gain#2575.  This module runs a resource config
through both paths and says how they differ.

``scripts/compare_resource_config_validation.py`` runs :func:`main` on the
published GRRs (ADR 0046).
"""
from __future__ import annotations

import argparse
import copy
import pathlib
import sys
from collections.abc import Callable, Iterator, Sequence
from itertools import starmap
from typing import Any, TextIO, cast

from cerberus import Validator
from pydantic import ValidationError

from gain.genomic_resources.gene_models.gene_models import GeneModels
from gain.genomic_resources.liftover_chain import LiftoverChain
from gain.genomic_resources.reference_genome import ReferenceGenome
from gain.genomic_resources.repository_ids import GR_CONF_FILE_NAME
from gain.genomic_resources.resource_config_model import (
    normalize_with_model,
)
from gain.genomic_resources.resource_implementation import (
    ResourceConfigValidationMixin,
)
from gain.utils.yaml_utils import parse_yaml


def _gene_score() -> type[ResourceConfigValidationMixin]:
    # Imported here, not at the top: `genomic_resources` imports no score
    # package at import time (see the docstring of `score_resource`).
    # pylint: disable=import-outside-toplevel
    from gain.gene_scores.gene_scores import GeneScore
    return GeneScore


def _position_score() -> type[ResourceConfigValidationMixin]:
    # Imported here, as `_gene_score` imports its class.
    # pylint: disable=import-outside-toplevel
    from gain.genomic_resources.genomic_scores import PositionScore
    return PositionScore


def _fragment_score() -> type[ResourceConfigValidationMixin]:
    # `cnv_collection` is the legacy type of a fragment score, and both
    # types load this class.
    # pylint: disable=import-outside-toplevel
    from gain.genomic_resources.genomic_scores import FragmentScore
    return FragmentScore


def _allele_score() -> type[ResourceConfigValidationMixin]:
    # Imported here, as `_gene_score` imports its class.
    # pylint: disable=import-outside-toplevel
    from gain.genomic_resources.genomic_scores import AlleleScore
    return AlleleScore


#: The resource kinds that validate with a resource config model, by the
#: ``type`` of their resource config.  Each value returns the class.
PORTED_KINDS: dict[str, Callable[[], type[ResourceConfigValidationMixin]]] = {
    "liftover_chain": lambda: LiftoverChain,
    "genome": lambda: ReferenceGenome,
    "gene_models": lambda: GeneModels,
    "gene_score": _gene_score,
    "position_score": _position_score,
    "fragment_score": _fragment_score,
    "cnv_collection": _fragment_score,
    "allele_score": _allele_score,
}


def normalize_by_schema(
    implementation: type[ResourceConfigValidationMixin],
    config: dict[str, Any],
) -> dict[str, Any] | None:
    """Run the cerberus schema of ``implementation`` on ``config``.

    Returns
    -------
    dict or None
        The normalized resource config, or ``None`` when the schema refuses
        ``config``.
    """
    # A fresh validator: cerberus keeps the state of a call on the instance.
    validator = Validator(implementation.get_schema())
    if not validator.validate(copy.deepcopy(config)):
        return None
    return cast("dict[str, Any]", validator.document)


def normalize_by_model(
    implementation: type[ResourceConfigValidationMixin],
    config: dict[str, Any],
) -> dict[str, Any] | None:
    """Run the resource config model of ``implementation`` on ``config``.

    Returns
    -------
    dict or None
        The normalized resource config, or ``None`` when the model refuses
        ``config``.
    """
    model = implementation.resource_config_model
    if model is None:
        raise ValueError(
            f"{implementation.__name__} has no resource config model")
    try:
        return normalize_with_model(model, copy.deepcopy(config))
    except ValidationError:
        return None


def same_document(first: Any, second: Any) -> bool:
    """Return whether two documents are equal, with the same types.

    ``==`` says that ``100`` equals ``100.0`` and ``True`` equals ``1``.  A
    normalized resource config that turns an int into a float is not the
    same document, so the comparison also checks the type of each value.
    """
    if type(first) is not type(second):
        return False
    if isinstance(first, dict):
        return first.keys() == second.keys() and all(
            same_document(value, second[key])
            for key, value in first.items())
    if isinstance(first, list | tuple):
        return len(first) == len(second) and all(
            starmap(same_document, zip(first, second, strict=True)))
    return bool(first == second)


def compare_resource_config(
    implementation: type[ResourceConfigValidationMixin],
    config: dict[str, Any],
) -> str | None:
    """Return how the two paths differ on ``config``, or ``None``."""
    by_schema = normalize_by_schema(implementation, config)
    by_model = normalize_by_model(implementation, config)
    if by_schema is None and by_model is None:
        return None
    if by_schema is None:
        return "the schema refuses the config and the model accepts it"
    if by_model is None:
        return "the schema accepts the config and the model refuses it"
    if not same_document(by_schema, by_model):
        return (
            f"the normalized configs differ: schema {by_schema!r}, "
            f"model {by_model!r}")
    return None


def _resource_configs(
    directory: pathlib.Path,
) -> Iterator[tuple[pathlib.Path, Any]]:
    for path in sorted(directory.rglob(GR_CONF_FILE_NAME)):
        with path.open(encoding="utf-8") as infile:
            yield path, parse_yaml(infile)


def compare_grr_directories(
    directories: Sequence[pathlib.Path], out: TextIO,
) -> int:
    """Compare each config of a ported kind under ``directories``.

    Print each difference to ``out``, then the count of differences.

    Returns
    -------
    int
        The count of differences.
    """
    differences = 0
    compared = 0
    for directory in directories:
        for path, config in _resource_configs(directory):
            if not isinstance(config, dict):
                continue
            kind = config.get("type")
            load = PORTED_KINDS.get(kind) if isinstance(kind, str) else None
            if load is None:
                continue
            implementation = load()
            compared += 1
            difference = compare_resource_config(implementation, config)
            if difference is not None:
                differences += 1
                print(f"{path}: {difference}", file=out)
    print(f"compared {compared} resource configs", file=out)
    print(f"differences: {differences}", file=out)
    return differences


def main(argv: Sequence[str] | None = None, out: TextIO | None = None) -> int:
    """Run the comparison on the GRR directories of ``argv``.

    Returns
    -------
    int
        0 when the two paths agree on each config, 1 otherwise.
    """
    parser = argparse.ArgumentParser(
        description=(
            "Validate each resource config of a ported kind with its "
            "cerberus schema and with its resource config model, and "
            "print each difference."))
    parser.add_argument(
        "directories", nargs="+", type=pathlib.Path, metavar="GRR_DIR")
    args = parser.parse_args(argv)
    for directory in args.directories:
        if not directory.is_dir():
            # A missing GRR would compare nothing and report a clean sweep.
            parser.error(f"not a directory: {directory}")
    differences = compare_grr_directories(
        args.directories, sys.stdout if out is None else out)
    return 0 if differences == 0 else 1
