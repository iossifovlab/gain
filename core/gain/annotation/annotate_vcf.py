from __future__ import annotations

import argparse
import gc
import itertools
import numbers
import os
import sys
import traceback
from collections.abc import Collection, Iterable, Sequence
from contextlib import chdir, closing
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType
from typing import Any, cast

from pysam import (
    TabixFile,
    VariantFile,
    VariantHeader,
    VariantRecord,
    tabix_compress,
    tabix_index,
)

from gain import __version__, logging
from gain.annotation.annotatable import VCFAllele
from gain.annotation.annotate_utils import (
    DEFAULT_BATCH_SIZE,
    add_common_annotation_arguments,
    add_input_files_to_task_graph,
    build_cli_genomic_context,
    cache_pipeline_resources,
    check_resource_locality,
    emit_annotation_plan,
    get_grr_from_context,
    get_pipeline_from_context,
    handle_default_args,
    maybe_remove_work_dir,
    maybe_wrap_reannotation,
    produce_partfile_paths,
    produce_regions,
    stringify,
)
from gain.annotation.annotation_config import (
    Attribute,
    RawAnnotatorsConfig,
    RawPipelineConfig,
)
from gain.annotation.annotation_factory import (
    build_annotation_pipeline,
)
from gain.annotation.annotation_pipeline import (
    AnnotationPipeline,
    ReannotationPipeline,
)
from gain.annotation.processing_pipeline import (
    Annotation,
    AnnotationPipelineAnnotatablesBatchFilter,
    AnnotationPipelineAnnotatablesFilter,
    AnnotationsWithSource,
)
from gain.genomic_resources.repository_factory import (
    build_genomic_resource_repository,
)
from gain.task_graph.cli_tools import TaskGraphCli
from gain.task_graph.graph import TaskGraph
from gain.utils.fs_utils import (
    is_compressed_filename,
    strip_compression_suffix,
    tabix_index_filename,
)
from gain.utils.processing_pipeline import Filter, PipelineProcessor, Source
from gain.utils.regions import Region
from gain.utils.verbosity_configuration import VerbosityConfiguration

logger = logging.getLogger("annotate_vcf")


@dataclass
class _InfoField:
    name: str
    number: str | None
    type: str | None
    description: str | None


class _VCFSource(Source):
    """Source for reading from VCF files."""

    def __init__(self, path: str):
        self.path = path
        self.vcf: VariantFile
        with VariantFile(self.path, "r") as infile:
            self.header = infile.header
        self.info = {
            k: _InfoField(
                name=v.name,
                number=v.number,
                type=v.type,
                description=v.description,
            )
            for k, v in self.header.info.items()
        }
        self._unreadable_warned: set[str] = set()
        self._too_few_warned: set[str] = set()

    def __enter__(self) -> _VCFSource:
        self.vcf = VariantFile(self.path, "r")
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> bool:
        if exc_type is not None:
            logger.error(
                "exception during annotation: %s, %s, %s",
                exc_type, exc_value, traceback.format_tb(exc_tb))

        self.vcf.close()

        return exc_type is None

    def _read_value(self, key: str, variant: VariantRecord) -> Any:
        """Return the value of a field; warn and return ``None`` on failure."""
        # The output record keeps the bytes of a value that is not UTF-8,
        # so such a value does not stop the annotation.  pysam raises
        # ``UnicodeDecodeError`` for it, but a plain ``ValueError`` when
        # the value is a single byte.
        try:
            return variant.info[key]
        except ValueError:
            if key not in self._unreadable_warned:
                self._unreadable_warned.add(key)
                logger.warning(
                    "cannot read the value of INFO field %s at "
                    "%s:%s; annotators get a missing value; further "
                    "unreadable values of this field are not reported",
                    key, variant.chrom, variant.pos)
            return None

    def _read_multi_value(self, key: str, variant: VariantRecord) -> Any:
        """Return the tuple of a ``Number=.`` field; ``None`` if missing."""
        value = self._read_value(key, variant)
        # pysam gives a missing value as one item: ``None`` for a number
        # and ``"."`` for a string.  A field that has only its key gives
        # an empty tuple.
        return None if value in {(), (None,), (".",)} else value

    def _read_allele_value(
        self, key: str, variant: VariantRecord, alt_idx: int,
    ) -> Any:
        """Return the value of one allele; ``None`` if it has no value."""
        values = self._read_value(key, variant)
        if not values:
            return None
        # A single ``.`` is a missing value for the whole field.
        if values in {(None,), (".",)}:
            return values[0]
        if alt_idx >= len(values):
            if key not in self._too_few_warned:
                self._too_few_warned.add(key)
                logger.warning(
                    "too few values for INFO field %s at %s:%s; annotators "
                    "get a missing value for each allele with no value; "
                    "further records with too few values of this field are "
                    "not reported",
                    key, variant.chrom, variant.pos)
            return None
        return values[alt_idx]

    def _convert_info(self, alt_idx: int, variant: VariantRecord) -> dict:
        result: dict[str, Any] = {}
        for k in variant.info:
            number = self.info[k].number
            if number == "G":
                # pysam cannot read a ``Number=G`` field of ``INFO``.  No
                # annotator reads it: ``_check_number_g_fields`` stops
                # such a run.  The output record keeps the value.
                result[k] = None
            elif number == "A":
                result[k] = self._read_allele_value(k, variant, alt_idx)
            elif number == ".":
                result[k] = self._read_multi_value(k, variant)
            else:
                result[k] = self._read_value(k, variant)
        return result

    def _convert(
        self, variant: VariantRecord,
    ) -> AnnotationsWithSource:
        # ``fetch`` skips a variant with no reference or no alternatives.
        ref = variant.ref
        alts = variant.alts
        assert ref is not None
        assert alts is not None
        annotations = [
            Annotation(
                VCFAllele(variant.chrom, variant.pos, ref, alt),
                self._convert_info(idx, variant),
            )
            for idx, alt in enumerate(alts)
        ]
        return AnnotationsWithSource(variant, annotations)

    def fetch(
        self, region: Region | None = None,
    ) -> Iterable[AnnotationsWithSource]:
        if region is None:
            in_file_iter = self.vcf.fetch()
            reg_start = 1
        else:
            assert region.start is not None
            in_file_iter = self.vcf.fetch(region.chrom,
                                          region.start - 1,
                                          region.stop)
            reg_start = region.start

        for vcf_var in in_file_iter:
            if vcf_var.pos < reg_start:
                continue
            if vcf_var.ref is None:
                logger.warning(
                    "vcf variant without reference: %s %s",
                    vcf_var.chrom, vcf_var.pos,
                )
                continue

            if vcf_var.alts is None:
                logger.info(
                    "vcf variant without alternatives: %s %s",
                    vcf_var.chrom, vcf_var.pos,
                )
                continue

            yield self._convert(vcf_var)


class _VCFBatchSource(Source):
    """Source for reading from VCF files in batches."""

    def __init__(
        self,
        path: str,
        batch_size: int = 500,
    ):
        self.source = _VCFSource(path)
        self.batch_size = batch_size

    def __enter__(self) -> _VCFBatchSource:
        self.source.__enter__()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> bool:
        if exc_type is not None:
            logger.error(
                "exception during annotation: %s, %s, %s",
                exc_type, exc_value, traceback.format_tb(exc_tb))

        self.source.__exit__(exc_type, exc_value, exc_tb)

        return exc_type is None

    def fetch(
        self, region: Region | None = None,
    ) -> Iterable[Sequence[AnnotationsWithSource]]:
        records = self.source.fetch(region)
        while batch := tuple(itertools.islice(records, self.batch_size)):
            yield batch


# pysam reserves the smallest int32 as the VCF missing value for Integer.
_VCF_INT_MIN = -(2**31) + 1
_VCF_INT_MAX = 2**31 - 1


def _coerce_info_value(
    value: Any, info_type: str | None,
) -> tuple[bool, Any]:
    """Convert a value to a declared VCF INFO type.

    Return ``(True, converted)`` when the value fits and ``(False, None)``
    when it does not. Only ``Integer`` and ``Float`` have limits. Every
    other type, and the missing value ``None``, fit unchanged. An
    ``Integer`` accepts an integral float such as ``5.0`` and converts it
    to ``int``.
    """
    if value is None or info_type not in {"Integer", "Float"}:
        return True, value
    if isinstance(value, bool) or not isinstance(value, numbers.Real):
        return False, None
    try:
        if info_type == "Float":
            return True, float(value)
        if not isinstance(value, numbers.Integral) \
                and not float(value).is_integer():
            return False, None
        integer = int(value)
    except OverflowError:
        return False, None
    if _VCF_INT_MIN <= integer <= _VCF_INT_MAX:
        return True, integer
    return False, None


# The most missing values that a fixed ``Number`` of the input can ask for.
# The input is not trusted: a few bytes of header could otherwise add
# megabytes to each output record.  htslib reads ``Number=-1`` as 1048575.
_MAX_MISSING_VALUES = 256


def _fit_info_values(
    values: list, number: str | int | None, info_type: str | None,
    n_alts: int,
) -> tuple[bool, list]:
    """Fit the values of a record to the declaration of the field.

    Return ``(True, values)`` when the values fit, and ``(False, missing)``
    when they do not.  ``missing`` holds as many missing values as the
    declaration asks for.  An empty ``missing`` means that the record must
    not have the field.  That is also the result for a fixed ``number``
    over ``_MAX_MISSING_VALUES``.
    """
    if info_type == "Flag":
        # pysam gives ``Number`` 0 for each Flag, but takes one value.
        # The membership test is the one of pysam: 1 and 0 pass too.
        fits = len(values) == 1 and values[0] in (True, False, None)
        return fits, values if fits else []
    expected = n_alts + 1 if number == "R" else number
    if not isinstance(expected, int) or len(values) == expected:
        return True, values
    if number != "R" and expected > _MAX_MISSING_VALUES:
        return False, []
    # pysam writes ``None`` in a String field as an empty value.
    missing = "." if info_type == "String" else None
    return False, [missing] * expected


def _has_info_value(values: list, info_type: str | None) -> bool:
    """Tell if a record loses anything when it loses these values."""
    # VCF writes a false Flag as no field, so its loss loses nothing.
    empty = (None, False, "") if info_type == "Flag" else (None, ".")
    return any(value not in empty for value in values)


class _VCFWriter(Filter):
    """A filter that writes variants to a VCF file."""

    def __init__(
        self,
        path: str,
        header: VariantHeader,
        annotation_attributes: Sequence[Attribute],
        attributes_to_delete: Sequence[str],
        copied_attributes: Collection[str] = (),
    ):
        self.path = path
        self.output_file: VariantFile
        self.header = self._update_header(
            header, annotation_attributes, attributes_to_delete)
        # The output record already holds the input value of a copied
        # attribute.  The context has one value for each allele, and that
        # does not fit every declared ``Number``, so a second write could
        # only lose or change the input value.
        self.computed_attributes = [
            attr for attr in annotation_attributes
            if attr.name not in copied_attributes
        ]
        self.attributes_to_delete = attributes_to_delete
        self._overflow_warned: set[str] = set()
        self._misfit_warned: set[str] = set()

    @staticmethod
    def _update_header(
        header: VariantHeader,
        annotation_attributes: Sequence[Attribute],
        attributes_to_delete: Sequence[str],
    ) -> VariantHeader:
        """Update a variant file's header with annotation."""
        header.add_meta("pipeline_annotation_tool", "GPF variant annotation.")

        annotation_attr_names = [attr.name for attr in annotation_attributes]

        for info_key in header.info:
            if info_key in attributes_to_delete \
               and info_key not in annotation_attr_names:
                header.info.remove_header(info_key)

        attributes = [
            attr for attr in annotation_attributes
            if attr.name not in header.info
        ]

        for attribute in attributes:
            description = attribute.spec.description \
                if attribute.spec else ""
            description = description.replace("\n", " ")
            description = description.replace('"', '\\"')
            header.info.add(attribute.name, "A", "String", description)

        return header

    @staticmethod
    def _convert_to_string(attr: Any) -> str:
        if isinstance(attr, list):
            attr = ";".join(stringify(a, vcf=True) for a in attr)
        elif isinstance(attr, dict):
            attr = ";".join(
                f"{k}:{v}"
                for k, v in attr.items()
            )
        return stringify(attr, vcf=True) \
            .replace(";", "|") \
            .replace(",", "|") \
            .replace(" ", "_")

    @staticmethod
    def _update_variant(
        vcf_var: VariantRecord,
        allele_annotations: list[dict],
        attributes: Sequence[Attribute],
        attributes_to_delete: Sequence[str],
        overflow_warned: set[str] | None = None,
        misfit_warned: set[str] | None = None,
    ) -> None:
        if overflow_warned is None:
            overflow_warned = set()
        if misfit_warned is None:
            misfit_warned = set()
        buffers: list[list] = [[] for _ in attributes]

        _VCFWriter._delete_attributes(vcf_var, attributes_to_delete)
        _VCFWriter._fill_buffers(
            vcf_var, allele_annotations, attributes, buffers,
            overflow_warned)
        _VCFWriter._write_buffers(
            vcf_var, attributes, buffers, misfit_warned)

    @staticmethod
    def _delete_attributes(
        vcf_var: VariantRecord,
        attributes_to_delete: Sequence[str],
    ) -> None:
        for col in attributes_to_delete:
            if col in vcf_var.info:
                del vcf_var.info[col]

    @staticmethod
    def _fill_buffers(
        vcf_var: VariantRecord,
        allele_annotations: list[dict],
        attributes: Sequence[Attribute],
        buffers: list[list],
        overflow_warned: set[str],
    ) -> None:
        for annotation in allele_annotations:
            for buff, attribute in zip(buffers, attributes, strict=True):
                value = annotation.get(attribute.name)
                info_type = vcf_var.header.info[attribute.name].type
                if info_type == "String":
                    value = _VCFWriter._convert_to_string(value)
                else:
                    fits, converted = _coerce_info_value(value, info_type)
                    if not fits \
                            and attribute.name not in overflow_warned:
                        overflow_warned.add(attribute.name)
                        logger.warning(
                            "attribute %s is declared as %s in the input "
                            "VCF and the value %r does not fit; writing "
                            "the missing value for it",
                            attribute.name, info_type, value)
                    value = converted
                buff.append(value)

    @staticmethod
    def _write_buffers(
        vcf_var: VariantRecord,
        attributes: Sequence[Attribute],
        buffers: list[list],
        misfit_warned: set[str],
    ) -> None:
        # If all the values for a given attribute are
        # empty (i.e. - "."), then that attribute has no
        # values to be written.  A value that the input carried under
        # the name of a computed attribute is dropped, otherwise it would
        # pass for a result of this annotation.
        for buff, attribute in zip(buffers, attributes, strict=True):
            values: list = []
            if any(value != "." for value in buff):
                field = vcf_var.header.info[attribute.name]
                fits, values = _fit_info_values(
                    buff, field.number, field.type, len(vcf_var.alts or ()))
                if not fits and attribute.name not in misfit_warned \
                        and _has_info_value(buff, field.type):
                    misfit_warned.add(attribute.name)
                    logger.warning(
                        "attribute %s has values at %s:%s that do not fit "
                        "its declaration in the input VCF (Number=%s, "
                        "Type=%s); the values are lost; further records "
                        "that lose the values of this attribute are not "
                        "reported",
                        attribute.name, vcf_var.chrom, vcf_var.pos,
                        field.number, field.type)
            if values:
                vcf_var.info[attribute.name] = values
            elif attribute.name in vcf_var.info:
                del vcf_var.info[attribute.name]

    def __enter__(self) -> _VCFWriter:
        self.output_file = VariantFile(self.path, "w", header=self.header)
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> bool:
        if exc_type is not None:
            logger.error(
                "exception during writing vcf: %s, %s, %s",
                exc_type, exc_value, exc_tb)

        self.output_file.close()

        return exc_type is None

    def filter(self, data: AnnotationsWithSource) -> None:
        data.source.translate(self.header)
        _VCFWriter._update_variant(
            data.source,
            [annotation.context for annotation in data.annotations],
            self.computed_attributes,
            self.attributes_to_delete,
            self._overflow_warned,
            self._misfit_warned,
        )
        self.output_file.write(data.source)


class _VCFBatchWriter(Filter):
    """A filter that writes batches of variants to a VCF file."""

    def __init__(
        self,
        path: str,
        header: VariantHeader,
        annotation_attributes: Sequence[Attribute],
        attributes_to_delete: Sequence[str],
        copied_attributes: Collection[str] = (),
    ):
        self.writer = _VCFWriter(
            path, header, annotation_attributes, attributes_to_delete,
            copied_attributes)

    def __enter__(self) -> _VCFBatchWriter:
        self.writer.__enter__()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> bool:
        if exc_type is not None:
            logger.error(
                "exception during writing vcf: %s, %s, %s",
                exc_type, exc_value, traceback.format_tb(exc_tb))

        self.writer.__exit__(exc_type, exc_value, exc_tb)

        return exc_type is None

    def filter(self, data: Sequence[AnnotationsWithSource]) -> None:
        for variant in data:
            self.writer.filter(variant)


def _annotate_vcf(
    output_path: str,
    pipeline_config: RawAnnotatorsConfig,
    grr_definition: dict[str, Any] | None,
    region: Region | None,
    args: dict[str, Any],
) -> None:
    """Annotate a VCF file using a processing pipeline."""
    build_cli_genomic_context(args)
    grr = build_genomic_resource_repository(definition=grr_definition)

    pipeline = build_annotation_pipeline(
        pipeline_config, grr,
        allow_repeated_attributes=args["allow_repeated_attributes"],
        work_dir=Path(args["work_dir"]),
    )

    pipeline = maybe_wrap_reannotation(pipeline, args, grr)
    attributes_to_delete = (
        pipeline.deleted_attributes
        if isinstance(pipeline, ReannotationPipeline) else [])

    _annotate_vcf_helper(
        args["input"],
        pipeline,
        output_path,
        args,
        region=region,
        attributes_to_delete=attributes_to_delete,
    )


def _concat(
    partfile_paths: list[str],
    output_path: str,
    keep_parts: bool,  # ruff: ignore[boolean-type-hint-positional-argument]
) -> None:
    """Concatenate multiple VCF files into a single VCF file *in order*."""
    # Get any header from the partfiles, they should all be equal
    # and usable as a final output header
    header_donor = VariantFile(partfile_paths[0], "r")
    output_file = VariantFile(
        output_path, "w",
        header=header_donor.header.copy(),
    )
    for path in partfile_paths:
        partfile = VariantFile(path, "r")
        for variant in partfile.fetch():
            output_file.write(variant)
        partfile.close()
    output_file.close()
    header_donor.close()

    if not keep_parts:
        for partfile_path in partfile_paths:
            os.remove(partfile_path)


def _build_argument_parser() -> argparse.ArgumentParser:
    """Construct and configure argument parser."""
    parser = argparse.ArgumentParser(
        description="Annotate VCF",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument(
        "-n", "--dry-run",
        help="Print the annotation/reannotation plan and exit without "
             "writing any output.",
        action="store_true",
        default=False,
    )
    add_common_annotation_arguments(parser)
    return parser


def _count_vcf_records(input_path: str, limit: int) -> int:
    """Count VCF records, short-circuiting at limit."""
    count = 0
    with VariantFile(input_path, "r") as vcf:
        for _ in vcf.fetch():
            count += 1
            if count >= limit:
                break
    return count


def _tabix_index(filepath: str, *, csi: bool = False) -> None:
    tabix_index(filepath, preset="vcf", force=True, csi=csi)


def _tabix_compress(filepath: str, output_path: str | None = None) -> None:
    if output_path is None:
        output_path = f"{filepath}.gz"
    tabix_compress(filepath, output_path, force=True)
    if os.path.exists(filepath):
        os.remove(filepath)


def _add_tasks_plaintext(
    args: dict[str, Any],
    task_graph: TaskGraph,
    output_path: str,
    pipeline_config: RawPipelineConfig,
    grr_definition: dict[str, Any],
) -> None:
    if is_compressed_filename(output_path):
        working_path = strip_compression_suffix(output_path)
        annotate_task = task_graph.create_task(
            "all_variants_annotate",
            _annotate_vcf,
            args=[
                working_path,
                pipeline_config,
                grr_definition,
                None,
                args,
            ],
            deps=[],
            intermediate_output_files=[working_path],
        )
        task_graph.create_task(
            "tabix_compress",
            _tabix_compress,
            args=[working_path, output_path],
            input_files=[working_path],
            output_files=[output_path],
            deps=[annotate_task],
        )
    else:
        task_graph.create_task(
            "all_variants_annotate",
            _annotate_vcf,
            args=[
                output_path,
                pipeline_config,
                grr_definition,
                None,
                args,
            ],
            deps=[],
            output_files=[output_path],
        )


def _add_tasks_tabixed(
    args: dict[str, Any],
    task_graph: TaskGraph,
    output_path: str,
    pipeline_config: RawPipelineConfig,
    grr_definition: dict[str, Any],
    *,
    use_csi: bool = False,
) -> None:
    # output_path carries the final compression suffix (.gz/.bgz); annotate
    # into the uncompressed working file, then compress to the final name.
    # Without a suffix, working_path would equal output_path and the compress
    # task would tabix_compress(out, out, force=True), truncating it in place.
    assert is_compressed_filename(output_path), (
        f"_add_tasks_tabixed: output_path must carry a compression suffix, "
        f"got {output_path!r}")
    working_path = strip_compression_suffix(output_path)
    input_path = args["input"]
    input_index = f"{input_path}.csi" if use_csi else f"{input_path}.tbi"
    with closing(TabixFile(input_path, index=input_index)) as pysam_file:
        regions = produce_regions(pysam_file, args["region_size"])
    file_paths = produce_partfile_paths(
        args["input"], regions, args["work_dir"])

    annotation_tasks = []
    for (region, file_path) in zip(regions, file_paths, strict=True):
        annotation_tasks.append(task_graph.create_task(
            f"part-{str(region).replace(':', '-')}",
            _annotate_vcf,
            args=[
                file_path,
                pipeline_config,
                grr_definition,
                region,
                args,
            ],
            deps=[],
            output_files=[file_path],
        ))

    concat_task = task_graph.create_task(
        "concat",
        _concat,
        args=[file_paths, working_path, args["keep_parts"]],
        input_files=file_paths,
        intermediate_output_files=[working_path],
        deps=annotation_tasks,
    )
    compress_task = task_graph.create_task(
        "tabix_compress",
        _tabix_compress,
        args=[working_path, output_path],
        input_files=[working_path],
        output_files=[output_path],
        deps=[concat_task])

    index_suffix = ".csi" if use_csi else ".tbi"
    task_graph.create_task(
        "tabix_index",
        _tabix_index,
        args=[output_path],
        kwargs={"csi": use_csi},
        input_files=[output_path],
        output_files=[f"{output_path}{index_suffix}"],
        deps=[compress_task])


def cli(argv: list[str] | None = None) -> None:
    """Entry point for running the VCF annotation tool."""
    if not argv:
        argv = sys.argv[1:]

    arg_parser = _build_argument_parser()
    args = vars(arg_parser.parse_args(argv))

    if args.get("version"):
        print(f"GAIn version: {__version__}")
        sys.exit(0)

    VerbosityConfiguration.set(args)

    args = handle_default_args(args)

    # Run inside work_dir so that intermediate files created by worker
    # processes land in work_dir instead of the launch directory. Workers
    # spawned by process_graph inherit this working directory.
    with chdir(args["work_dir"]):
        context = build_cli_genomic_context(args)
        pipeline = get_pipeline_from_context(context)
        grr = get_grr_from_context(context)
        assert grr.definition is not None

        check_resource_locality(
            pipeline,
            lambda limit: _count_vcf_records(args["input"], limit),
            allow_remote=args["allow_remote_resources"],
        )

        cache_pipeline_resources(grr, pipeline)

        if args.get("reannotate") or args.get("dry_run"):
            emit_annotation_plan(args, pipeline, grr)

        if args.get("dry_run"):
            pipeline.close()
            maybe_remove_work_dir(args, result=True)
            return

        output_path = args["output"]
        region_size = args["region_size"]

        task_graph = TaskGraph()
        input_index = tabix_index_filename(args["input"])
        if input_index and region_size > 0:
            _add_tasks_tabixed(
                args,
                task_graph,
                output_path,
                pipeline.raw,
                grr.definition,
                use_csi=input_index.endswith(".csi"),
            )
        else:
            logger.info(
                "input %s cannot be split into genomic regions; "
                "forcing sequential execution (-j 1)",
                args["input"])
            args["jobs"] = 1
            _add_tasks_plaintext(
                args,
                task_graph,
                output_path,
                pipeline.raw,
                grr.definition,
            )

        add_input_files_to_task_graph(args, task_graph)
        result = TaskGraphCli.process_graph(task_graph, **args)

    pipeline.close()
    gc.collect()
    maybe_remove_work_dir(args, result=result)


def _check_number_g_fields(
    header: VariantHeader,
    pipeline: AnnotationPipeline,
    computed_attributes: Collection[str],
) -> None:
    """Raise ``ValueError`` if the run needs the value of a ``Number=G`` field.

    pysam can neither read nor write such a field of ``INFO``.
    """
    number_g_fields = {
        name for name, field in header.info.items() if field.number == "G"}

    for annotator in pipeline.annotators:
        for attr in annotator.attributes:
            if attr.name in number_g_fields and not attr.internal:
                raise ValueError(
                    f"the input VCF declares the INFO field {attr.name} as "
                    f"Number=G, so annotate_vcf cannot write the computed "
                    f"attribute {attr.name}; give the attribute another "
                    f"name")
        for name in annotator.used_context_attributes:
            # An annotator that runs may compute the attribute.  The reader
            # then gets the computed value, not the value of the input.
            if name in number_g_fields and name not in computed_attributes:
                raise ValueError(
                    f"the input VCF declares the INFO field {name} as "
                    f"Number=G, so the annotator "
                    f"{annotator.get_info().type} cannot read its value")


def _annotate_vcf_helper(
    input_path: str,
    pipeline: AnnotationPipeline,
    output_path: str,
    args: dict[str, Any], *,
    region: Region | None = None,
    attributes_to_delete: Sequence[str] | None = None,
) -> None:
    """Annotate a columns file using a processing pipeline."""
    annotation_attributes = [
        attr for attr in pipeline.get_attributes()
        if not attr.internal
    ]

    # A reannotation runs only some of the annotators.  The attributes of
    # the others are copied from the input.
    computed_attributes = {
        attr.name
        for annotator in pipeline.annotators
        for attr in annotator.attributes
    }
    copied_attributes = {
        attr.name for attr in annotation_attributes
    } - computed_attributes

    attributes_to_delete = attributes_to_delete or []
    batch_size = cast(int, args.get("batch_size", DEFAULT_BATCH_SIZE))

    source: Source
    filters: list[Filter] = []

    if batch_size <= 0:
        source = _VCFSource(input_path)
        header = source.header.copy()
        _check_number_g_fields(header, pipeline, computed_attributes)
        filters.extend([
            AnnotationPipelineAnnotatablesFilter(pipeline),
            _VCFWriter(output_path,
                       header,
                       annotation_attributes,
                       attributes_to_delete,
                       copied_attributes),
        ])
    else:
        source = _VCFBatchSource(
            input_path, batch_size=batch_size)
        header = source.source.header.copy()
        _check_number_g_fields(header, pipeline, computed_attributes)
        filters.extend([
            AnnotationPipelineAnnotatablesBatchFilter(pipeline),
            _VCFBatchWriter(output_path,
                            header,
                            annotation_attributes,
                            attributes_to_delete,
                            copied_attributes),
        ])

    with PipelineProcessor(source, filters) as processor:
        processor.process_region(region)


def annotate_vcf(
    input_path: str,
    pipeline: AnnotationPipeline,
    output_path: str,
    args: dict[str, Any], *,
    region: Region | None = None,
    attributes_to_delete: Sequence[str] | None = None,
) -> None:
    """Annotate a columns file using a processing pipeline."""
    temp_output_path = output_path
    if is_compressed_filename(output_path):
        temp_output_path = strip_compression_suffix(output_path)

    _annotate_vcf_helper(
        input_path,
        pipeline,
        temp_output_path,
        args,
        region=region,
        attributes_to_delete=attributes_to_delete,
    )
    if is_compressed_filename(output_path):
        # honor the explicit compression suffix (.gz/.bgz)
        _tabix_compress(temp_output_path, output_path)
    elif is_compressed_filename(input_path):
        # uncompressed output name + compressed input: default to .gz
        _tabix_compress(temp_output_path)
