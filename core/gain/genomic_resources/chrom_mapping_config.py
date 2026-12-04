"""The resource config model of the ``chrom_mapping`` block.

Gene models and genomic scores rename the chromosomes of their file with a
``chrom_mapping`` block.  The block holds at most one of its three keys:

- ``filename``: a file that maps each chromosome name to a new name.
- ``add_prefix``: a prefix that each chromosome name gets.
- ``del_prefix``: a prefix that each chromosome name loses.
"""
from __future__ import annotations

from typing import Any

from pydantic import model_validator

from gain.genomic_resources.resource_config_model import (
    ResourceConfigModel,
    omittable,
)

#: The keys of the block that exclude each other.
_EXCLUSIVE_KEYS = ("filename", "add_prefix", "del_prefix")


class ChromMapping(ResourceConfigModel):
    """The ``chrom_mapping`` block of a resource config."""

    filename: str = omittable()
    add_prefix: str = omittable()
    del_prefix: str = omittable()

    @model_validator(mode="before")
    @classmethod
    def _refuse_two_exclusive_keys(cls, data: Any) -> Any:
        """Refuse a block that holds two or more of its exclusive keys.

        The rule counts the keys that are present, not their values, so
        ``add_prefix: ""`` next to ``filename`` is refused.
        """
        if not isinstance(data, dict):
            return data
        present = [key for key in _EXCLUSIVE_KEYS if key in data]
        if len(present) > 1:
            raise ValueError(
                f"the keys {', '.join(present)} exclude each other")
        return data
