# pylint: disable=W0621,C0114,C0116,W0212
"""A pipeline the cache closed is retired for good (#2710).

A request can hold a ``ThreadSafePipeline`` while a save of the same id
replaces the cache entry, and the cache then closes the old pipeline. The
request's later ``annotate`` must not reopen the closed pipeline: the cache
has detached it, so no one would close the files of the reopen.
"""
from collections.abc import Callable
from typing import Any

import pytest
from gain.annotation.annotatable import Position
from gain.genomic_resources.repository import GenomicResourceRepo
from pytest_mock import MockerFixture

from web_annotation.pipeline_cache import (
    LRUPipelineCache,
    PipelineClosed,
    ThreadSafePipeline,
)

CONFIG = "- position_score: scores/pos1"
OTHER_CONFIG = "- position_score: scores/pos2"


def _annotate(pipeline: ThreadSafePipeline) -> Any:
    return pipeline.annotate(Position("chr1", 3), {})


def _batch_annotate(pipeline: ThreadSafePipeline) -> Any:
    return pipeline.batch_annotate([Position("chr1", 3)])


def _open(pipeline: ThreadSafePipeline) -> Any:
    return pipeline.open()


OPERATIONS = pytest.mark.parametrize(
    "operation,wrapped_name",
    [
        (_annotate, "annotate"),
        (_batch_annotate, "batch_annotate"),
        (_open, "open"),
    ],
    ids=["annotate", "batch_annotate", "open"],
)


@OPERATIONS
def test_replaced_pipeline_refuses_to_run(
    test_grr: GenomicResourceRepo,
    mocker: MockerFixture,
    operation: Callable[[ThreadSafePipeline], Any],
    wrapped_name: str,
) -> None:
    cache = LRUPipelineCache(test_grr, 4)
    cache.put_pipeline("A", CONFIG)
    old = cache.get_pipeline("A")
    wrapped = mocker.spy(old.pipeline, wrapped_name)

    cache.put_pipeline("A", OTHER_CONFIG)
    cache.get_pipeline("A")

    with pytest.raises(PipelineClosed):
        operation(old)
    wrapped.assert_not_called()
    assert all(not annotator.is_open() for annotator in old.annotators)
