"""The ``chrom_mapping`` block admits at most one of its three keys.

Gene models and genomic scores share the model of the block (gain#2571).
The cerberus schema states the rule with ``excludes``, which checks the
presence of a key, not its value.
"""
from __future__ import annotations

import itertools
from typing import Any

import pytest
from gain.genomic_resources.chrom_mapping_config import ChromMapping
from pydantic import ValidationError

_A_VALUE = {
    "filename": "chrom_map.txt",
    "add_prefix": "chr",
    "del_prefix": "chr",
}


@pytest.mark.parametrize("key", list(_A_VALUE))
def test_the_chrom_mapping_accepts_each_key_alone(key: str) -> None:
    block = {key: _A_VALUE[key]}

    mapping = ChromMapping.model_validate(block)

    assert mapping.model_dump(exclude_unset=True) == block


@pytest.mark.parametrize(
    "keys", [
        pytest.param(pair, id="-".join(pair))
        for pair in itertools.combinations(_A_VALUE, 2)
    ])
def test_the_chrom_mapping_refuses_each_pair_of_keys(
    keys: tuple[str, str],
) -> None:
    block = {key: _A_VALUE[key] for key in keys}

    with pytest.raises(ValidationError) as refusal:
        ChromMapping.model_validate(block)

    [error] = refusal.value.errors()
    assert all(key in error["msg"] for key in keys)


def test_the_chrom_mapping_counts_a_key_with_an_empty_value() -> None:
    block: dict[str, Any] = {"filename": "chrom_map.txt", "add_prefix": ""}

    with pytest.raises(ValidationError):
        ChromMapping.model_validate(block)
