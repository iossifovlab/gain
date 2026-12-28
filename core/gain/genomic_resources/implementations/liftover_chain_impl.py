"""Provides LiftOver chain resource."""

from __future__ import annotations

import copy
import json
from typing import Any, ClassVar

from gain import logging
from gain.genomic_resources import GenomicResource
from gain.genomic_resources.cli_errors import report_resource_failure
from gain.genomic_resources.liftover_block_table import BlockTableReader
from gain.genomic_resources.liftover_chain import (
    build_liftover_chain_from_resource,
)
from gain.genomic_resources.repository import GenomicResourceRepo
from gain.genomic_resources.resource_implementation import (
    DEFAULT_STATISTICS_REGION_SIZE,
    GenomicResourceImplementation,
    InfoImplementationMixin,
)
from gain.task_graph.graph import TaskDesc, TaskGraph
from gain.templates.markdown_support import render_markdown as markdown

logger = logging.getLogger(__name__)


class LiftoverChainImplementation(
    GenomicResourceImplementation,
    InfoImplementationMixin,
):
    """Defines Lift Over chain resource implementation."""

    def __init__(self, resource: GenomicResource):

        super().__init__(resource)
        self.liftover_chain = build_liftover_chain_from_resource(self.resource)

    template_name: ClassVar[str] = "liftover_chain.jinja"

    def _get_template_data(self) -> dict[str, Any]:
        info = copy.deepcopy(self.config)
        info["format"] = self.liftover_chain.format

        if self.liftover_chain.chrom_variant_coordinates is not None:
            if "del_prefix" in self.liftover_chain.chrom_variant_coordinates:
                prefix = self.liftover_chain\
                    .chrom_variant_coordinates["del_prefix"]
                info["variant_chrom"] = (
                    f"Deletes chrom prefix {prefix}"
                    " from variants before performing liftover."
                )
            elif "add_prefix" in self.liftover_chain.chrom_variant_coordinates:
                prefix = self.liftover_chain\
                    .chrom_variant_coordinates["add_prefix"]
                info["variant_chrom"] = (
                    f"Adds chrom prefix {prefix}"
                    " to variants before performing liftover."
                )

        if self.liftover_chain.chrom_target_coordinates is not None:
            if "del_prefix" in self.liftover_chain.chrom_target_coordinates:
                prefix = self.liftover_chain\
                    .chrom_target_coordinates["del_prefix"]
                info["target_chrom"] = (
                    f"Deletes chrom prefix {prefix}"
                    " from variants after performing liftover."
                )
            elif "add_prefix" in self.liftover_chain.chrom_target_coordinates:
                prefix = self.liftover_chain\
                    .chrom_target_coordinates["add_prefix"]
                info["target_chrom"] = (
                    f"Adds chrom prefix {prefix}"
                    " to variants after performing liftover."
                )
        if "meta" in info:
            info["meta"] = markdown(str(info["meta"]))
        return info

    def get_info(self, **kwargs: Any) -> str:  # ruff: ignore[unused-method-argument]
        return InfoImplementationMixin.get_info(self)

    def get_statistics_info(self, **kwargs: Any) -> str:  # ruff: ignore[unused-method-argument]
        return InfoImplementationMixin.get_statistics_info(self)

    def calc_info_hash(self) -> bytes:
        return b"placeholder"

    def calc_statistics_hash(self) -> bytes:
        if self.liftover_chain.format == "chain":
            return b"placeholder"
        manifest = self.resource.get_manifest()
        return json.dumps({
            "config": {
                "format": self.liftover_chain.format,
            },
            "files_md5": {
                file_name: manifest[file_name].md5
                for file_name in sorted(self.liftover_chain.files)},
        }, sort_keys=True, indent=2).encode()

    def create_statistics_build_tasks(
        self, *,
        region_size: int = DEFAULT_STATISTICS_REGION_SIZE,  # ruff: ignore[unused-method-argument]
        grr: GenomicResourceRepo | None = None,  # ruff: ignore[unused-method-argument]
    ) -> list[TaskDesc]:
        if self.liftover_chain.format == "chain":
            return []
        return [TaskGraph.make_task(
            f"{self.resource_id}_check_block_table",
            self._check_block_table,
            args=[self.resource, self.liftover_chain.config["filename"]],
            deps=[])]

    @staticmethod
    def _check_block_table(resource: GenomicResource, filename: str) -> None:
        """Refuse a bad block table; the task writes no statistics.

        The task graph's own report names no resource, so the task reports
        each error here and raises it again.
        """
        try:
            BlockTableReader(resource, filename).check_rows()
        except Exception as err:
            report_resource_failure(
                err, f"could not check the block table {filename} of",
                resource.resource_id)
            raise
