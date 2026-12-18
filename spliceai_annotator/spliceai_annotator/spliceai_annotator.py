from __future__ import annotations

import logging
import sys
import textwrap
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from functools import cached_property
from types import ModuleType
from typing import Any, ClassVar, cast

import numpy as np
from gain.annotation.annotatable import Annotatable, VCFAllele
from gain.annotation.annotation_config import (
    AnnotatorInfo,
)
from gain.annotation.annotation_pipeline import (
    AnnotationPipeline,
    Annotator,
    AttributeSpec,
)
from gain.annotation.annotator_base import (
    AnnotatedValues,
    AnnotatorBase,
    fold_own_values,
)
from gain.annotation.utils import (
    find_annotator_gene_models,
    find_annotator_reference_genome,
)
from gain.genomic_resources.gene_models import (
    TranscriptModel,
)

from spliceai_annotator import spliceai_annotator_impl as impl
from spliceai_annotator.utils import one_hot_encode

logger = logging.getLogger(__name__)


def _module_cleaner(root_module: str) -> None:
    modules_to_remove = [
        module_name for module_name in sys.modules
        if module_name == root_module or
        module_name.startswith(f"{root_module}.")
    ]

    modules_to_remove = sorted(
        modules_to_remove, key=lambda mn: -mn.count("."))

    to_remove = {}
    for module_name in modules_to_remove:
        module = sys.modules[module_name]
        to_remove[module_name] = module

    for module_name, module in to_remove.items():
        del sys.modules[module_name]
        del module


@dataclass
class _AnnotationRequest:
    vcf_allele: VCFAllele
    x_ref: np.ndarray
    x_alt: np.ndarray
    strand: str
    gene: str
    transcripts: list[str]
    # Offset from the variant to the nearest exon boundary of the gene's
    # transcripts, on the same axis as the reported delta positions.
    # Only computed when masking is on.
    exon_boundary_offset: int | None
    context: Any
    batch_index: int = -1


def reset_annotation_request(req: _AnnotationRequest) -> None:
    del req.vcf_allele
    del req.x_ref
    del req.x_alt


def _nearest_exon_boundary_offset(
    transcripts: Sequence[TranscriptModel], pos: int,
) -> int:
    """Offset from ``pos`` to the nearest exon start or end.

    Mirrors Illumina SpliceAI's ``get_pos_data``: the boundaries are
    pooled and sorted, so a tie between ``-k`` and ``+k`` resolves to
    ``-k`` exactly as its ``min(np.union1d(...), key=abs)`` does.
    """
    boundaries = sorted({
        boundary
        for transcript in transcripts
        for exon in transcript.exons
        for boundary in (exon.start, exon.stop)
    })
    return min((b - pos for b in boundaries), key=abs)


@dataclass
class _AnnotationResult:
    request: _AnnotationRequest
    y: np.ndarray


def reset_annotation_result(result: _AnnotationResult) -> None:
    reset_annotation_request(result.request)
    del result.request
    del result.y


@dataclass
class _BatchResult:
    results: list[_AnnotationResult]


class SpliceAIAnnotator(AnnotatorBase):
    """SpliceAI annotator class."""
    DEFAULT_DISTANCE = 50
    DEFAULT_MAX_INSERTION_LENGTH = 200
    # The batch path builds and predicts the one-hot windows of at most
    # this many alleles at a time, whatever the batch size of the pipeline.
    MAX_ALLELES_PER_PREDICTION = 500

    def __init__(
        self,
        pipeline: AnnotationPipeline,
        info: AnnotatorInfo,
    ):
        gene_models = find_annotator_gene_models(info, pipeline.repository)

        genome = find_annotator_reference_genome(
            info, gene_models, pipeline, pipeline.repository)

        info.documentation += textwrap.dedent("""

SpliceAI Annotator plugin uses 
<a href="https://www.cell.com/cell/fulltext/S0092-8674(18)31629-5">SpliceAI</a>
models to predict splice site variant effects.

""")  # ruff: ignore[trailing-whitespace]
        info.resources += [genome.resource, gene_models.resource]

        super().__init__(pipeline, info)

        self.genome = genome
        self.gene_models = gene_models
        self._distance = int(info.parameters.get(
            "distance", self.DEFAULT_DISTANCE))
        if self._distance < 0 or self._distance > 5000:
            logger.warning(
                "distance %s is out of range. "
                "Setting it to 50.", self._distance,
            )
            self._distance = self.DEFAULT_DISTANCE
        logger.info(
            "SpliceAI annotator distance set to %d", self._distance,
        )
        self._mask = int(info.parameters.get("mask", 0))
        if self._mask not in [0, 1]:
            logger.warning(
                "mask %s is out of range. "
                "Setting it to 0.", self._mask,
            )
            self._mask = 0
        self._max_insertion_length = int(info.parameters.get(
            "max_insertion_length", self.DEFAULT_MAX_INSERTION_LENGTH))
        if self._max_insertion_length < 1 or self._max_insertion_length > 2000:
            logger.warning(
                "max_insertion_length %s is out of range. "
                "Setting it to default (%s).", self._max_insertion_length,
                self.DEFAULT_MAX_INSERTION_LENGTH,
            )
            self._max_insertion_length = self.DEFAULT_MAX_INSERTION_LENGTH
        self._backend = impl.spliceai_backend_name(
            info.parameters.get("backend"))
        self._backend_module: ModuleType | None = None
        self._models: list | None = None

    @property
    def backend(self) -> str:
        """The name of the SpliceAI backend that this annotator runs."""
        return self._backend

    _ATTR_DEFAULTS: ClassVar[dict[str, dict[str, Any]]] = {
        "gene":         {"aggregator": "join(,)"},
        "transcript_ids": {"aggregator": "join(,)"},
        "DS_AG":        {"aggregator": "max"},
        "DS_AL":        {"aggregator": "max"},
        "DS_DG":        {"aggregator": "max"},
        "DS_DL":        {"aggregator": "max"},
        "DS_MAX":       {"aggregator": "max"},
        "DP_AG":        {"aggregator": "join(;)"},
        "DP_AL":        {"aggregator": "join(;)"},
        "DP_DG":        {"aggregator": "join(;)"},
        "DP_DL":        {"aggregator": "join(;)"},
        "ref_A_p":      {"aggregator": "join(;)"},
        "ref_D_p":      {"aggregator": "join(;)"},
        "alt_A_p":      {"aggregator": "join(;)"},
        "alt_D_p":      {"aggregator": "join(;)"},
        "delta_score":  {"aggregator": "join(;)"},
    }

    def get_attribute_specs(self) -> dict[str, AttributeSpec]:
        return {
            "gene": AttributeSpec(
                source="gene", value_type="str",
                description="Gene symbol",
                is_default=True, internal_default=False,
            ),
            "transcript_ids": AttributeSpec(
                source="transcript_ids", value_type="str",
                description="Transcript IDs",
                is_default=True, internal_default=False,
            ),
            "DS_AG": AttributeSpec(
                source="DS_AG", value_type="float",
                description="Delta score for acceptor gain",
                is_default=True, internal_default=False,
            ),
            "DS_AL": AttributeSpec(
                source="DS_AL", value_type="float",
                description="Delta score for acceptor loss",
                is_default=True, internal_default=False,
            ),
            "DS_DG": AttributeSpec(
                source="DS_DG", value_type="float",
                description="Delta score for donor gain",
                is_default=True, internal_default=False,
            ),
            "DS_DL": AttributeSpec(
                source="DS_DL", value_type="float",
                description="Delta score for donor loss",
                is_default=True, internal_default=False,
            ),
            "DS_MAX": AttributeSpec(
                source="DS_MAX", value_type="float",
                description="Maximum delta score",
                is_default=True, internal_default=False,
            ),
            "DP_AG": AttributeSpec(
                source="DP_AG", value_type="int",
                description="Delta position for acceptor gain",
                is_default=False, internal_default=False,
            ),
            "DP_AL": AttributeSpec(
                source="DP_AL", value_type="int",
                description="Delta position for acceptor loss",
                is_default=False, internal_default=False,
            ),
            "DP_DG": AttributeSpec(
                source="DP_DG", value_type="int",
                description="Delta position for donor gain",
                is_default=False, internal_default=False,
            ),
            "DP_DL": AttributeSpec(
                source="DP_DL", value_type="int",
                description="Delta position for donor loss",
                is_default=False, internal_default=False,
            ),
            "ref_A_p": AttributeSpec(
                source="ref_A_p", value_type="str",
                description="Reference acceptor probabilities",
                is_default=False, internal_default=True,
            ),
            "ref_D_p": AttributeSpec(
                source="ref_D_p", value_type="str",
                description="Reference donor probabilities",
                is_default=False, internal_default=True,
            ),
            "alt_A_p": AttributeSpec(
                source="alt_A_p", value_type="str",
                description="Alternative acceptor probabilities",
                is_default=False, internal_default=True,
            ),
            "alt_D_p": AttributeSpec(
                source="alt_D_p", value_type="str",
                description="Alternative donor probabilities",
                is_default=False, internal_default=True,
            ),
            "delta_score": AttributeSpec(
                source="delta_score", value_type="str",
                description="Delta score calculated using SpliceAI models."
                "These include delta scores (DS) and "
                "delta positions (DP) for acceptor gain (AG), "
                "acceptor loss (AL), "
                "donor gain (DG), and donor loss (DL). "
                "<br/>Format: <em>"
                "ALLELE|SYMBOL|DS\\_AG|DS\\_AL|DS\\_DG|DS\\_DL|"
                "DP\\_AG|DP\\_AL|DP\\_DG|DP\\_DL"
                "</em>",
                is_default=False, internal_default=False,
            ),
        }

    def get_attribute_defaults(self, spec: AttributeSpec) -> dict[str, Any]:
        return dict(self._ATTR_DEFAULTS.get(spec.source, {}))

    def close(self) -> None:
        logger.info("Closing SpliceAI annotator")
        if not self.is_open():
            logger.info("SpliceAI annotator is not open, skipping close")
            return

        self.genome.close()
        self.gene_models.close()
        # Drops only this annotator's reference: the process keeps the models
        # of the backend for any other annotator that shares them.
        self._models = None
        if self._backend_module is not None:
            self._backend_module.spliceai_close()

        super().close()

    def open(self) -> Annotator:
        # The backend loads first: a backend without its library raises
        # `ImportError` before the genome and the gene models open.
        self._backend_module = impl.load_spliceai_backend(self._backend)
        self._models = impl.spliceai_models(self._backend)

        self.genome.open()
        self.gene_models.load()
        return super().open()

    def _spliceai_predict(self, models: list, x: np.ndarray) -> np.ndarray:
        assert self._backend_module is not None
        return cast(
            np.ndarray, self._backend_module.spliceai_predict(models, x))

    @cached_property
    def _width(self) -> int:
        return 10000 + 2 * self._distance + 1

    @property
    def _batch_width(self) -> int:
        # Must stay in sync with _width, which tests patch directly; caching
        # _batch_width lets stale values survive past the patch teardown.
        return self._width + self._max_insertion_length

    def _is_valid_annotatable(
        self, annotatable: Annotatable,
    ) -> bool:
        if annotatable is None:
            return False
        if not isinstance(annotatable, VCFAllele):
            return False
        if any(c in {".", "-", "*", ">", "<"} for c in annotatable.alt):
            logger.warning(
                "Skipping record (strange alt): %s", annotatable,
            )
            return False

        if len(annotatable.ref) > 2 * self._distance:
            logger.warning(
                "Skipping record (ref too long): %s", annotatable,
            )
            return False

        if len(annotatable.ref) > 1 and len(annotatable.alt) > 1:
            logger.warning(
                "Skipping record (complex VCFAllele): %s", annotatable,
            )
            return False

        # A deletion whose removed span exceeds the model half-window
        # (ref_len - 1 > distance) cannot be padded faithfully: the sequential
        # path reconstructs it as Illumina SpliceAI does, but the batch path
        # silently produces different (wrong) positions/scores. Rather than
        # emit values that depend on which code path ran, refuse the record.
        if len(annotatable.ref) - 1 > self._distance:
            logger.warning(
                "Skipping record (deletion longer than distance=%s; "
                "ref_len-1 > distance is not faithfully paddable): %s",
                self._distance, annotatable,
            )
            return False

        if len(annotatable.alt) > self._max_insertion_length:
            logger.warning(
                "Skipping record (alt too long): %s; alt longer than %s",
                annotatable, self._max_insertion_length,
            )
            return False
        return True

    def _annotation_requests(
        self, annotatable: Annotatable,
        context: dict[str, Any],
        batch_index: int = -1,
    ) -> list[_AnnotationRequest] | None:
        logger.debug(
            "creating annotation request for %s", annotatable)
        assert isinstance(annotatable, VCFAllele)

        if not self._is_valid_annotatable(annotatable):
            return None

        assert not (len(annotatable.ref) > 1 and len(annotatable.alt) > 1)

        transcripts = self.gene_models.gene_models_by_location(
            annotatable.chromosome,
            annotatable.pos,
        )
        if not transcripts:
            return None

        width = self._width
        seq = self._ref_sequence(annotatable)
        if len(seq) != width:
            logger.warning(
                "Skipping record (near chromosome end): %s", annotatable,
            )
            return None
        ref_len = len(annotatable.ref)
        if seq[width // 2: width // 2 + ref_len] != annotatable.ref:
            logger.warning(
                "Skipping record (wrong reference): %s", annotatable,
            )
            return None

        genes = defaultdict(list)
        for transcript in transcripts:
            genes[transcript.gene].append(transcript)

        requests: list[_AnnotationRequest] = []
        for gene, transcripts in genes.items():
            tx = (
                min(t.tx[0] for t in transcripts),
                max(t.tx[1] for t in transcripts),
            )
            strands = [t.strand for t in transcripts]
            if not all(s == strands[0] for s in strands):
                logger.warning(
                    "Skipping record (mixed strands): %s", annotatable,
                )
                return None
            strand = strands[0]

            xref, xalt = self._seq_padding(
                seq, tx, annotatable,
                batch_mode=(batch_index >= 0),
            )
            xref_one_hot = one_hot_encode(xref)[None, :]
            xalt_one_hot = one_hot_encode(xalt)[None, :]

            if strand == "-":
                xref_one_hot = xref_one_hot[:, ::-1, ::-1]
                xalt_one_hot = xalt_one_hot[:, ::-1, ::-1]

            assert xref_one_hot.shape[1] <= self._batch_width
            assert xalt_one_hot.shape[1] <= self._batch_width

            xref_one_hot = np.concat((
                xref_one_hot,
                np.zeros((
                    1,
                    self._batch_width - xref_one_hot.shape[1],
                    xref_one_hot.shape[2],
                ), dtype=np.int8)),
                axis=1,
            )
            xalt_one_hot = np.concat((
                xalt_one_hot,
                np.zeros((
                    1,
                    self._batch_width - xalt_one_hot.shape[1],
                    xalt_one_hot.shape[2],
                ), dtype=np.int8)),
                axis=1,
            )

            requests.append(
                _AnnotationRequest(
                    vcf_allele=annotatable,
                    x_ref=xref_one_hot,
                    x_alt=xalt_one_hot,
                    strand=strand,
                    gene=gene,
                    transcripts=[t.tr_id for t in transcripts],
                    exon_boundary_offset=_nearest_exon_boundary_offset(
                        transcripts, annotatable.pos,
                    ) if self._mask else None,
                    context=context,
                    batch_index=batch_index,
                ))
        return requests

    def _do_annotate(
        self, annotatable: Annotatable,
        context: dict[str, Any],
    ) -> AnnotatedValues:
        assert isinstance(annotatable, VCFAllele)
        requests = self._annotation_requests(
            annotatable, context, batch_index=-1,
        )
        if requests is None:
            return self._empty_result()
        assert requests is not None

        annotation_results = [
            self._predict_sequential(request)
            for request in requests
        ]
        result = self._format_results(annotation_results)
        for res in annotation_results:
            reset_annotation_result(res)
        annotation_results.clear()

        return result

    def _format_results(
        self,
        annotation_results: list[_AnnotationResult],
    ) -> AnnotatedValues:
        results: dict[str, list[Any]] = defaultdict(list)
        for res in annotation_results:
            y = res.y
            request = res.request
            idx_pa = (y[1, :, 1] - y[0, :, 1]).argmax()
            idx_na = (y[0, :, 1] - y[1, :, 1]).argmax()
            idx_pd = (y[1, :, 2] - y[0, :, 2]).argmax()
            idx_nd = (y[0, :, 2] - y[1, :, 2]).argmax()

            pa = (y[1, idx_pa, 1] - y[0, idx_pa, 1])
            na = (y[0, idx_na, 1] - y[1, idx_na, 1])
            pd = (y[1, idx_pd, 2] - y[0, idx_pd, 2])
            nd = (y[0, idx_nd, 2] - y[1, idx_nd, 2])

            if request.exon_boundary_offset is not None:
                # Illumina's -M 1: a gain on the annotated boundary and a
                # loss off it are expected, so they score zero.
                boundary = request.exon_boundary_offset + self._distance
                pa = pa * (idx_pa != boundary)
                na = na * (idx_na == boundary)
                pd = pd * (idx_pd != boundary)
                nd = nd * (idx_nd == boundary)

            results["gene"].append(request.gene)
            results["transcript_ids"].append(
                    ",".join(request.transcripts),
                )
            results["DS_AG"].append(pa)
            results["DS_AL"].append(na)
            results["DS_DG"].append(pd)
            results["DS_DL"].append(nd)
            results["DS_MAX"].append(max(pa, na, pd, nd))
            results["DP_AG"].append(idx_pa - self._distance)
            results["DP_AL"].append(idx_na - self._distance)
            results["DP_DG"].append(idx_pd - self._distance)
            results["DP_DL"].append(idx_nd - self._distance)

            results["ref_A_p"].append(
                    ",".join(
                        [f"{p:.4f}" for p in y[0, :, 1]],
                    ))
            results["ref_D_p"].append(
                    ",".join(
                        [f"{p:.4f}" for p in y[0, :, 2]],
                    ))
            results["alt_A_p"].append(
                    ",".join(
                        [f"{p:.4f}" for p in y[1, :, 1]],
                    ))
            results["alt_D_p"].append(
                    ",".join(
                        [f"{p:.4f}" for p in y[1, :, 2]],
                    ))
            results["delta_score"].append(
                    f"{request.vcf_allele.alt}|{request.gene}|"
                    f"{pa:.2f}|{na:.2f}|"
                    f"{pd:.2f}|{nd:.2f}|"
                    f"{idx_pa - self._distance}|"
                    f"{idx_na - self._distance}|"
                    f"{idx_pd - self._distance}|"
                    f"{idx_nd - self._distance}",
                )

        if not results:
            return self._empty_result()
        # One entry per (gene, transcript-set) request, folded by the
        # aggregator each attribute names -- `join(,)` over the genes,
        # `max` over the delta scores.  The annotator folds for itself
        # since gain#1133 retired the base's reduce step, and
        # `_ATTR_DEFAULTS` gives every attribute an aggregator, so every
        # one of these is reduced.
        return fold_own_values(self._attributes, results)

    def _ref_sequence(self, annotatable: VCFAllele) -> str:
        width = self._width
        return self.genome.get_sequence(
            annotatable.chromosome,
            annotatable.pos - width // 2,
            annotatable.pos + width // 2,
        )

    def _predict_sequential(
            self, req: _AnnotationRequest,
    ) -> _AnnotationResult:

        assert self._models is not None

        y_ref = self._spliceai_predict(
            self._models, req.x_ref,
        )
        y_alt = self._spliceai_predict(
            self._models, req.x_alt,
        )

        y = self._prediction_padding_sequential(req, y_ref, y_alt)

        return _AnnotationResult(req, y)

    def _prediction_padding_sequential(
        self, req: _AnnotationRequest,
        y_ref: np.ndarray, y_alt: np.ndarray,
    ) -> np.ndarray:
        logger.debug("processing prediction for %s", req.vcf_allele)

        ref_len = len(req.vcf_allele.ref)
        alt_len = len(req.vcf_allele.alt)

        if alt_len == 1 and ref_len >= 1:
            # substitution or deletion
            y_ref = y_ref[:, :2 * self._distance + 1, :]
            y_alt = y_alt[:, :2 * self._distance + 1, :]
        else:
            # insertion
            assert ref_len == 1

            y_ref = y_ref[:, :2 * self._distance + 1, :]
            y_alt = y_alt[:, :2 * self._distance + alt_len, :]

        y_ref = y_ref[:, :2 * self._distance + 1, :]
        y_alt = y_alt[:, :2 * self._distance + (alt_len - ref_len + 1), :]

        if req.strand == "-":
            y_ref = y_ref[:, ::-1]
            y_alt = y_alt[:, ::-1]

        if ref_len > 1 and alt_len == 1:
            # deletion
            y_alt = np.concatenate([
                y_alt[:, :self._distance + 1],
                np.zeros((1, ref_len - 1, 3)),
                y_alt[:, self._distance + 1:]],
                axis=1)
        elif ref_len == 1 and alt_len > 1:
            # insertion
            y_alt = np.concatenate([
                y_alt[:, :self._distance],
                np.max(
                    y_alt[:, self._distance: self._distance + alt_len],
                    axis=1)[:, None, :],
                y_alt[:, self._distance + alt_len:]],
                axis=1)

        return np.concatenate([y_ref, y_alt])

    def _prediction_padding_batch(
        self, req: _AnnotationRequest,
        y_ref: np.ndarray, y_alt: np.ndarray,
    ) -> np.ndarray:
        logger.debug("processing prediction for %s", req.vcf_allele)

        ref_len = len(req.vcf_allele.ref)
        alt_len = len(req.vcf_allele.alt)

        if alt_len == 1 and ref_len >= 1:
            # substitution or deletion
            y_ref = y_ref[:, :2 * self._distance + 1, :]
            y_alt = y_alt[:, :2 * self._distance + 1, :]
        else:
            # insertion
            assert ref_len == 1

            y_ref = y_ref[:, :2 * self._distance + 1, :]
            y_alt = y_alt[:, :2 * self._distance + alt_len, :]

        if req.strand == "-":
            y_ref = y_ref[:, ::-1]
            y_alt = y_alt[:, ::-1]
        if ref_len > 1 and alt_len == 1:
            # deletion
            y_alt = np.concatenate([
                y_alt[:, :self._distance + alt_len],
                np.zeros((1, min(self._distance, ref_len - 1), 3)),
                y_alt[:, self._distance + 1:-(ref_len - 1)]],
                axis=1)
        elif ref_len == 1 and alt_len > 1:
            # insertion
            y_alt = np.concatenate([
                y_alt[:, :self._distance],
                np.max(
                    y_alt[:, self._distance: self._distance + alt_len],
                    axis=1)[:, None, :],
                y_alt[:, self._distance + alt_len:]],
                axis=1)

        assert y_ref.shape == y_alt.shape, (
            f"y_ref shape {y_ref.shape} != y_alt shape {y_alt.shape}; "
            f"allele: {req.vcf_allele}")

        return np.concatenate([y_ref, y_alt])

    def _predict_batch(
        self, reqs: Sequence[_AnnotationRequest],
    ) -> _BatchResult:
        assert self._models is not None
        assert len(reqs) > 0
        assert all(reqs[0].x_alt.shape == req.x_alt.shape
                   for req in reqs)

        x_ref_batch = np.concatenate(
            [req.x_ref for req in reqs], axis=0)
        x_alt_batch = np.concatenate(
            [req.x_alt for req in reqs], axis=0)
        logger.info(
            "predicting a batch of request: %s; %s", len(reqs),
            x_alt_batch.shape,
        )

        assert self._models is not None
        y_ref_batch = self._spliceai_predict(
            self._models, x_ref_batch,
        )
        y_alt_batch = self._spliceai_predict(
            self._models, x_alt_batch,
        )

        del x_ref_batch
        del x_alt_batch

        logger.debug(
            "transforming results",
        )
        results = []
        for i, req in enumerate(reqs):
            y_ref = np.copy(y_ref_batch[i:i + 1, :, :])
            y_alt = np.copy(y_alt_batch[i:i + 1, :, :])
            y = self._prediction_padding_batch(req, y_ref, y_alt)
            results.append(_AnnotationResult(req, y))
        logger.debug(
            "returning results: %d", len(results),
        )
        del y_ref_batch
        del y_alt_batch
        return _BatchResult(
            results=results,
        )

    def _seq_padding(
            self, seq: str,
            tx_region: tuple[int, int],
            annotatable: Annotatable, *,
            batch_mode: bool = False,
    ) -> tuple[str, str]:
        assert isinstance(annotatable, VCFAllele)
        padding = (
            max(self._width // 2 + tx_region[0] - annotatable.pos, 0),
            max(self._width // 2 - tx_region[1] + annotatable.pos, 0))
        xref = "N" * padding[0] + \
            seq[padding[0]:self._width - padding[1]] + \
            "N" * padding[1]
        xalt = xref[:self._width // 2] + \
            annotatable.alt + xref[self._width // 2 + len(annotatable.ref):]

        if batch_mode and len(xref) > len(xalt):
            # deletions
            xalt = xalt.ljust(len(xref), "N")
            assert len(xref) == len(xalt)

        return xref, xalt

    def _do_batch_annotate(
        self,
        annotatables: Sequence[Annotatable | None],
        contexts: list[dict[str, Any]],
        batch_work_dir: str | None = None,  # ruff: ignore[unused-method-argument]
    ) -> list[AnnotatedValues]:
        chunk_size = self.MAX_ALLELES_PER_PREDICTION
        results: list[AnnotatedValues] = []
        for start in range(0, len(annotatables), chunk_size):
            results.extend(self._annotate_chunk(
                annotatables[start:start + chunk_size],
                contexts[start:start + chunk_size],
            ))
        return results

    def _annotate_chunk(
        self,
        annotatables: Sequence[Annotatable | None],
        contexts: Sequence[dict[str, Any]],
    ) -> list[AnnotatedValues]:
        annotations: dict[int, list[_AnnotationResult]] = defaultdict(list)

        batches = defaultdict(list)
        for batch_index, (annotatable, context) in enumerate(zip(
                annotatables, contexts, strict=True)):
            if not isinstance(annotatable, VCFAllele):
                annotations[batch_index] = []
                continue
            requests = self._annotation_requests(
                annotatable, context, batch_index,
            )
            if requests is None:
                annotations[batch_index] = []
                continue
            for request in requests:
                batches[request.x_alt.shape[1]].append(request)
        logger.info(
            "batching requests: %s", {k: len(v) for k, v in batches.items()},
        )
        batch_results = []
        for batch_index, batch_requests in enumerate(batches.values()):
            logger.info(
                "processing batch %d/%d with %d requests",
                batch_index + 1, len(batches), len(batch_requests),
            )
            if len(batch_requests) == 0:
                continue
            batch_result = self._predict_batch(batch_requests)
            batch_results.append(batch_result)
            for bresult in batch_result.results:
                batch_index = bresult.request.batch_index
                annotations[batch_index].append(bresult)

        results = []
        for _batch_index, res in sorted(annotations.items()):
            if len(res) == 0:
                results.append(self._empty_result())
                continue

            results.append(self._format_results(res))

        for batch_result in batch_results:
            for r in batch_result.results:
                reset_annotation_result(r)
            del batch_result.results

        return results
