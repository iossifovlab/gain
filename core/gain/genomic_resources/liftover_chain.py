"""Provides LiftOver chain resource."""

from __future__ import annotations

import gzip
from collections.abc import Sequence
from itertools import starmap
from threading import RLock
from typing import ClassVar, Literal

from pydantic import BaseModel, Field
from pyliftover import LiftOver

from gain import logging
from gain.genomic_resources import GenomicResource
from gain.genomic_resources.liftover_block_table import BlockTableReader
from gain.genomic_resources.memo import WeakMemo
from gain.genomic_resources.repository import GenomicResourceRepo
from gain.genomic_resources.repository_factory import (
    build_genomic_resource_repository,
)
from gain.genomic_resources.resource_config_model import (
    BaseResourceConfig,
    RequiredFilename,
    ResourceConfigModel,
    omittable,
)
from gain.genomic_resources.resource_errors import MalformedResourceError
from gain.genomic_resources.resource_implementation import (
    ResourceConfigValidationMixin,
)
from gain.genomic_resources.utils import read_resource_id_label

logger = logging.getLogger(__name__)


class ChromPrefixRename(ResourceConfigModel):
    """One side of the ``chrom_prefix`` block of a liftover chain."""

    del_prefix: str = omittable()
    add_prefix: str = omittable()


class ChromPrefix(ResourceConfigModel):
    """The ``chrom_prefix`` block of a liftover chain."""

    variant_coordinates: ChromPrefixRename = omittable()
    target_coordinates: ChromPrefixRename = omittable()


LiftoverChainFormat = Literal["chain", "parquet"]


class LiftoverChainConfig(BaseResourceConfig, RequiredFilename):
    """The resource config model of a liftover chain."""

    format: LiftoverChainFormat = omittable()
    # Nullable for the bare `chrom_prefix:` line a curator leaves when
    # commenting its subsections out; it reads as absent.
    chrom_prefix: ChromPrefix | None = Field(default=None)


class LiftoverChain(ResourceConfigValidationMixin):
    """Convert coordinates between assemblies with a liftover chain.

    The ``filename`` of the resource names a UCSC chain file or a Parquet
    block table. `open` loads a chain file into a ``pyliftover`` object.
    It checks only the columns of a block table, and each conversion then
    queries the table with DuckDB. `convert_coordinate` and
    `convert_coordinates` need an open chain, and they are safe to call
    from several threads. Build the chain with
    `build_liftover_chain_from_resource_id`.

    Parameters
    ----------
    resource : GenomicResource
        A resource of type ``liftover_chain``.

    Attributes
    ----------
    resource : GenomicResource
        The resource that holds the data file.
    config : dict
        The validated and normalized resource configuration.
    format : str
        The format of the data file, ``chain`` or ``parquet``. It is the
        ``format`` of the configuration. Without that field, a
        ``filename`` that ends in ``.parquet`` means ``parquet``, and
        every other name means ``chain``.
    source_genome_id : str or None
        The id from the ``source_genome`` label, or ``None`` when the
        label is absent or unusable.
    target_genome_id : str or None
        The id from the ``target_genome`` label, or ``None`` when the
        label is absent or unusable.
    resource_config_model : type
        ``LiftoverChainConfig``, the pydantic model that validates the
        resource configuration.

    Raises
    ------
    ValueError
        If the type of the resource is not ``liftover_chain``.
    """

    resource_config_model: ClassVar[type[BaseModel] | None] = \
        LiftoverChainConfig

    def __init__(self, resource: GenomicResource):

        self.resource = resource
        self.lock = RLock()

        config = resource.get_config()
        if resource.get_type() != "liftover_chain":
            logger.error(
                "trying to use genomic resource %s "
                "as a liftover chain but its type is %s; %s",
                resource.resource_id, resource.get_type(), config)
            raise ValueError(f"wrong resource type: {config}")

        # The chain declares a resource config model, so it runs it
        # (ADR 0031, ADR 0046).
        self.config = self.validate_and_normalize_schema(config, resource)
        self.format: LiftoverChainFormat = self.config.get("format") or (
            "parquet" if self.config["filename"].endswith(".parquet")
            else "chain")

        chrom_prefix = self.config.get("chrom_prefix")
        if chrom_prefix is None:
            self.chrom_variant_coordinates = None
            self.chrom_target_coordinates = None
        else:
            self.chrom_variant_coordinates = chrom_prefix.get(
                "variant_coordinates", None)
            self.chrom_target_coordinates = chrom_prefix.get(
                "target_coordinates", None)

        self.liftover: LiftOver | None = None
        self._block_table: BlockTableReader | None = None

        # Asked of the resource rather than read off the config, and
        # through the label narrowing rather than straight off the
        # mapping: the model just run holds `meta.labels` to a mapping,
        # but says nothing about the values in it. An int or a list used to
        # satisfy these annotations and reach `get_resource` as itself,
        # where it raised `TypeError` naming neither the chain nor the
        # label.  The annotator that consumes both ids already handles
        # `None` -- it takes each as a parameter and falls back to the
        # label -- so an unusable one now behaves as absent (gain#1053).
        self.source_genome_id: str | None = read_resource_id_label(
            resource, "source_genome")
        self.target_genome_id: str | None = read_resource_id_label(
            resource, "target_genome")

    # A chain is not a context manager and holds nothing to release. The
    # method exists for symmetry with the other resource objects.
    def close(self) -> None:
        """Do nothing: a chain holds no resource to release."""

    def open(self) -> LiftoverChain:
        """Load the chain file, or check the columns of the block table.

        Returns
        -------
        LiftoverChain
            This chain, so the call chains. A call on an open chain does
            nothing.

        Raises
        ------
        MalformedResourceError
            If a file in the ``chain`` format is not gzipped, or a file in
            the ``parquet`` format is not a Parquet file, or a column of
            the block table is absent or has another type. The content of
            a gzipped chain file is not checked, and an error of
            ``gzip`` or ``pyliftover`` passes through.
        """
        with self.lock:
            if self.is_open():
                return self

            if self.format == "parquet":
                block_table = BlockTableReader(
                    self.resource, self.config["filename"])
                block_table.check_footer()
                self._block_table = block_table
            else:
                self.liftover = self._load_chain_file()
            return self

    def _load_chain_file(self) -> LiftOver:
        filename: str = self.config["filename"]
        try:
            with self.resource.open_raw_file(
                    filename, "rb", compression=True) as chain_file:
                return LiftOver(chain_file)
        except gzip.BadGzipFile as error:
            raise MalformedResourceError(
                f"<{self.resource.resource_id}> is malformed: the file "
                f"{filename} is not a gzipped chain file: {error}",
            ) from error

    def is_open(self) -> bool:
        """Return True when `open` succeeded."""
        with self.lock:
            return self.liftover is not None or self._block_table is not None

    @property
    def files(self) -> set[str]:
        """Return the names of the files of the resource that the chain uses."""
        return {self.config["filename"]}

    @staticmethod
    def map_chromosome(chrom: str, mapping: dict[str, str] | None) -> str:
        """Rename a chromosome (contig) name.

        Parameters
        ----------
        chrom : str
            The contig name.
        mapping : dict, optional
            A ``chrom_prefix`` entry. Its ``del_prefix`` is removed first,
            then its ``add_prefix`` is prepended.

        Returns
        -------
        str
            The renamed contig. The name is unchanged when ``mapping`` is
            ``None`` or empty.
        """
        if not mapping:
            return chrom
        if "del_prefix" in mapping:
            del_prefix = mapping["del_prefix"]
            chrom = chrom.removeprefix(del_prefix)
        if "add_prefix" in mapping:
            add_prefix = mapping["add_prefix"]
            chrom = f"{add_prefix}{chrom}"
        return chrom

    def convert_coordinate(
        self, chrom: str,
        pos: int,
    ) -> tuple[str, int, str, int] | None:
        """Lift over a genomic coordinate.

        The ``variant_coordinates`` rename applies before the lift and the
        ``target_coordinates`` rename applies after it. In the ``parquet``
        format each call is one query, so convert many positions with
        `convert_coordinates`.

        Parameters
        ----------
        chrom : str
            The contig name in the naming of the caller.
        pos : int
            The 1-based position.

        Returns
        -------
        tuple of (str, int, str, int) or None
            The target contig, the target 1-based position, the strand of
            the target and the chain score. ``None`` when the position is
            in no aligned block of the chain. When the chain maps the
            position to more than one target, the first one is returned.

        Raises
        ------
        ValueError
            If the chain is not open.
        """
        source_chrom, source_pos = self._to_chain_naming(chrom, pos)
        if self._block_table is not None:
            return self._to_caller_naming(
                self._block_table.lookup_one(source_chrom, source_pos))
        if self.liftover is None:
            raise self._not_open()

        hits = self.liftover.convert_coordinate(source_chrom, source_pos)
        if not hits:
            return None
        if len(hits) > 1:
            logger.info(
                "liftover_variant: liftover returns more than one target "
                "position: %s", hits)
        assert hits[0][2] in {"+", "-"}
        return self._to_caller_naming(hits[0])

    def convert_coordinates(
        self, coordinates: Sequence[tuple[str, int]],
    ) -> list[tuple[str, int, str, int] | None]:
        """Lift over a batch of genomic coordinates.

        The result of each coordinate is the result of
        `convert_coordinate`. In the ``parquet`` format the whole batch is
        one query.

        Parameters
        ----------
        coordinates : sequence of (str, int)
            The contig names in the naming of the caller and the 1-based
            positions.

        Returns
        -------
        list
            One result for each coordinate, in the input order. A result
            is a tuple of the target contig, the target 1-based position,
            the strand of the target and the chain score, or ``None`` when
            the position is in no aligned block of the chain.

        Raises
        ------
        ValueError
            If the chain is not open.
        """
        if self._block_table is not None:
            hits = self._block_table.lookup(
                list(starmap(self._to_chain_naming, coordinates)))
            return [self._to_caller_naming(hit) for hit in hits]
        if self.liftover is None:
            raise self._not_open()
        return list(starmap(self.convert_coordinate, coordinates))

    def _not_open(self) -> ValueError:
        return ValueError(
            f"liftover chain <{self.resource.resource_id}> is not open")

    def _to_chain_naming(self, chrom: str, pos: int) -> tuple[str, int]:
        """Rename the source contig and make the source position 0-based."""
        # DuckDB does not bind a numpy integer.
        return (
            self.map_chromosome(chrom, self.chrom_variant_coordinates),
            int(pos) - 1)

    def _to_caller_naming(
        self, hit: tuple[str, int, str, int] | None,
    ) -> tuple[str, int, str, int] | None:
        """Rename the target contig and make the target position 1-based."""
        if hit is None:
            return None
        tchrom, tpos, strand, score = hit
        return (
            self.map_chromosome(tchrom, self.chrom_target_coordinates),
            tpos + 1, strand, score)


_INMEMORY_CACHE: WeakMemo[tuple[str, str, str], LiftoverChain] = WeakMemo()


def build_liftover_chain_from_resource(
    resource: GenomicResource,
) -> LiftoverChain:
    """Build the liftover chain of a resource.

    The chain is memoized for each resource while the program holds it. A
    second call for the same resource then returns the same chain, which
    may already be open. A call after the program drops the chain builds a
    new one.

    Parameters
    ----------
    resource : GenomicResource
        A resource of type ``liftover_chain``.

    Returns
    -------
    LiftoverChain
        The chain. It is not open until the caller calls ``open``.

    Raises
    ------
    ValueError
        If ``resource`` is ``None`` or its type is not ``liftover_chain``.
    """
    if resource is None:
        raise ValueError(f"missing resource {resource}")

    if resource.get_type() != "liftover_chain":
        logger.error(
            "trying to use genomic resource %s "
            "as a liftover chaing but its type is %s;",
            resource.resource_id, resource.get_type())
        raise ValueError(f"wrong resource type: {resource.resource_id}")

    return _INMEMORY_CACHE.get_or_build(
        resource.get_memo_key(), lambda: LiftoverChain(resource))


def build_liftover_chain_from_resource_id(
    resource_id: str, grr: GenomicResourceRepo | None = None,
) -> LiftoverChain:
    """Build the liftover chain of a resource, found by its id.

    Parameters
    ----------
    resource_id : str
        The id of a resource of type ``liftover_chain``.
    grr : GenomicResourceRepo, optional
        The repository to search. The default repository is built when
        this is ``None``.

    Returns
    -------
    LiftoverChain
        The chain, memoized while the program holds it. It may already be
        open.

    Raises
    ------
    FileNotFoundError
        If the repository has no resource with this id.
    ValueError
        If the type of the resource is not ``liftover_chain``.
    """
    if grr is None:
        grr = build_genomic_resource_repository()
    return build_liftover_chain_from_resource(
        grr.get_resource(resource_id))
