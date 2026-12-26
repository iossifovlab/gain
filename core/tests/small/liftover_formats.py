"""Give the fixture GRRs their liftover chain in either format."""
import pathlib

from gain.genomic_resources import liftover_chain_to_parquet
from gain.genomic_resources.repository import (
    GR_CONF_FILE_NAME,
    GenomicResourceRepo,
)
from gain.genomic_resources.testing import build_filesystem_test_repository

#: The two formats of a ``liftover_chain`` resource.
CHAIN_FORMATS = ("chain", "parquet")

_CHAIN_FILE = "liftover.chain.gz"
_PARQUET_FILE = "liftover.parquet"


def grr_in_chain_format(
    root_path: pathlib.Path, chain_format: str,
    chain_id: str = "liftover_chain",
) -> GenomicResourceRepo:
    """Return the GRR at ``root_path`` with its chain in ``chain_format``.

    The chain resource holds ``liftover.chain.gz``. For ``parquet``, the
    block table of that file replaces it, in the directory and in the
    config.
    """
    if chain_format == "parquet":
        resource_dir = root_path / chain_id
        chain_file = resource_dir / _CHAIN_FILE
        assert liftover_chain_to_parquet.main(
            [str(chain_file), str(resource_dir / _PARQUET_FILE)]) == 0
        chain_file.unlink()
        config_file = resource_dir / GR_CONF_FILE_NAME
        config = config_file.read_text()
        assert config.count(_CHAIN_FILE) == 1
        config_file.write_text(config.replace(_CHAIN_FILE, _PARQUET_FILE))
    return build_filesystem_test_repository(root_path)
