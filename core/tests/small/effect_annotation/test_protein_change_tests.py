# pylint: disable=W0621,C0114,C0116,W0212,W0613
from typing import cast

import pytest
from gain.effect_annotation.annotator import (
    AnnotationRequestFactory,
    EffectAnnotator,
    Variant,
)
from gain.effect_annotation.effect_checkers.protein_change import (
    ProteinChangeEffectChecker,
)
from gain.genomic_resources.gene_models import Exon, TranscriptModel

from .mocks import TranscriptModelMock


@pytest.fixture(scope="session")
def transcript_model(exons: list[Exon], coding: list[Exon]) -> TranscriptModel:
    return cast(
        TranscriptModel, TranscriptModelMock("+", 65, 110, exons, coding))


@pytest.fixture(scope="session")
def effect_checker() -> ProteinChangeEffectChecker:
    return ProteinChangeEffectChecker()


def _codon_as_amino_acid(codon: str) -> str:
    return codon


def _always_asn(_codon: str) -> str:
    return "Asn"


def test_missense(
    annotator: EffectAnnotator,
    transcript_model: TranscriptModel,
    effect_checker: ProteinChangeEffectChecker,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    variant = Variant(loc="1:66", ref="ABC", alt="DEF")
    request = AnnotationRequestFactory.create_annotation_request(
        annotator, variant, transcript_model,
    )
    monkeypatch.setattr(request, "cod2aa", _codon_as_amino_acid)
    effect = effect_checker.get_effect(request)
    assert effect is not None
    assert effect.effect == "missense"


def test_nonsense(
    annotator: EffectAnnotator,
    transcript_model: TranscriptModel,
    effect_checker: ProteinChangeEffectChecker,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    variant = Variant(loc="1:65", ref="ABC", alt="End")
    request = AnnotationRequestFactory.create_annotation_request(
        annotator, variant, transcript_model,
    )
    monkeypatch.setattr(request, "cod2aa", _codon_as_amino_acid)
    effect = effect_checker.get_effect(request)
    assert effect is not None
    assert effect.effect == "nonsense"


def test_synonymous(
    annotator: EffectAnnotator,
    transcript_model: TranscriptModel,
    effect_checker: ProteinChangeEffectChecker,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    variant = Variant(loc="1:65", ref="ABC", alt="End")
    request = AnnotationRequestFactory.create_annotation_request(
        annotator, variant, transcript_model,
    )
    monkeypatch.setattr(request, "cod2aa", _always_asn)
    effect = effect_checker.get_effect(request)
    assert effect is not None
    assert effect.effect == "synonymous"


def test_multiple_codons_missense(
    annotator: EffectAnnotator,
    transcript_model: TranscriptModel,
    effect_checker: ProteinChangeEffectChecker,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    variant = Variant(loc="1:66", ref="ABCDEF", alt="abcdef")
    request = AnnotationRequestFactory.create_annotation_request(
        annotator, variant, transcript_model,
    )
    monkeypatch.setattr(request, "cod2aa", _codon_as_amino_acid)
    effect = effect_checker.get_effect(request)
    assert effect is not None
    assert effect.effect == "missense"


def test_multiple_codons_nonsense(
    annotator: EffectAnnotator,
    transcript_model: TranscriptModel,
    effect_checker: ProteinChangeEffectChecker,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    variant = Variant(loc="1:65", ref="ABCDEF", alt="EndPBC")
    request = AnnotationRequestFactory.create_annotation_request(
        annotator, variant, transcript_model,
    )
    monkeypatch.setattr(request, "cod2aa", _codon_as_amino_acid)
    effect = effect_checker.get_effect(request)
    assert effect is not None
    assert effect.effect == "nonsense"


def test_multiple_codons_synonymous(
    annotator: EffectAnnotator,
    transcript_model: TranscriptModel,
    effect_checker: ProteinChangeEffectChecker,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    variant = Variant(loc="1:65", ref="ABCDEF", alt="AAABBB")
    request = AnnotationRequestFactory.create_annotation_request(
        annotator, variant, transcript_model,
    )
    monkeypatch.setattr(request, "cod2aa", _always_asn)
    effect = effect_checker.get_effect(request)
    assert effect is not None
    assert effect.effect == "synonymous"
