"""Compare the cerberus path and the model path of the ported resource kinds.

Usage::

    python scripts/compare_resource_config_validation.py <grr dir>...

The script reads each ``genomic_resource.yaml`` under the GRR directories.
It validates each resource config of a ported kind with the cerberus schema
of the kind and with its resource config model. It prints each difference,
then the count of differences. It exits 0 only when the count is 0.

The logic lives in ``gain.genomic_resources.resource_config_comparison``.
ADR 0046 says when the operator runs the script.
"""
import sys
from collections.abc import Sequence
from typing import TextIO

from gain.genomic_resources import resource_config_comparison


def main(argv: Sequence[str] | None = None, out: TextIO | None = None) -> int:
    """Run the comparison; see the module docstring."""
    return resource_config_comparison.main(argv, out)


if __name__ == "__main__":
    sys.exit(main())
