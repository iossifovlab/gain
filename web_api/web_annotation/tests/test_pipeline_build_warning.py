# pylint: disable=W0621,C0114,C0116,W0212
import logging
import threading
import time

import pytest
from gain.genomic_resources.repository import GenomicResourceRepo
from gain.utils.zulip_logging import ZULIP_LOGGER_NAME
from pytest_django.fixtures import SettingsWrapper

from web_annotation.pipeline_cache import LRUPipelineCache, ThreadSafePipeline

CONFIG = "- position_score: scores/pos1"
_real_build = LRUPipelineCache._load_pipeline_raw


def _zulip_warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        record.getMessage()
        for record in caplog.records
        if record.name == ZULIP_LOGGER_NAME
        and record.levelno == logging.WARNING
    ]


def _build_seconds(message: str) -> float:
    return float(message.split(" took ", 1)[1].split(" s", 1)[0])


def _slow_build(delay: float) -> object:
    def build(
        raw: str,
        grr: GenomicResourceRepo,
        pipeline_id: str = "unknown",
    ) -> ThreadSafePipeline:
        time.sleep(delay)
        return _real_build(raw, grr, pipeline_id)
    return staticmethod(build)


def test_slow_loaded_build_logs_one_warning(
    test_grr: GenomicResourceRepo,
    settings: SettingsWrapper,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    settings.PIPELINE_BUILD_WARN_SECONDS = 0.05
    monkeypatch.setattr(
        LRUPipelineCache, "_load_pipeline_raw", _slow_build(0.2))
    cache = LRUPipelineCache(test_grr, 2)

    with caplog.at_level(logging.WARNING, logger=ZULIP_LOGGER_NAME):
        cache.put_pipeline("slow-pipeline", CONFIG)
        cache.get_pipeline_future("slow-pipeline").result(timeout=30)

    warnings = _zulip_warnings(caplog)
    assert len(warnings) == 1
    message = warnings[0]
    assert "slow-pipeline" in message
    assert "loaded" in message
    assert "scores/pos1" in message
    assert _build_seconds(message) >= 0.2


def test_slow_failed_build_logs_one_warning_with_the_first_line(
    test_grr: GenomicResourceRepo,
    settings: SettingsWrapper,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    settings.PIPELINE_BUILD_WARN_SECONDS = 0.05
    error = ValueError("bad\x1bvalue\nsecond line of the config")

    def failing_build(
        raw: str,
        grr: GenomicResourceRepo,
        pipeline_id: str = "unknown",
    ) -> ThreadSafePipeline:
        time.sleep(0.2)
        raise error

    monkeypatch.setattr(
        LRUPipelineCache, "_load_pipeline_raw", staticmethod(failing_build))
    cache = LRUPipelineCache(test_grr, 2)
    failures: list[BaseException] = []
    failed = threading.Event()

    def on_fail(exc: BaseException) -> None:
        failures.append(exc)
        failed.set()

    with caplog.at_level(logging.WARNING, logger=ZULIP_LOGGER_NAME):
        cache.put_pipeline(
            "broken-pipeline", CONFIG, fail_load_callback=on_fail)
        assert failed.wait(timeout=30)

    warnings = _zulip_warnings(caplog)
    assert len(warnings) == 1
    message = warnings[0]
    assert "broken-pipeline" in message
    assert "failed" in message
    assert "ValueError" in message
    assert "bad\\x1bvalue" in message
    assert "second line" not in message
    # Zulip renders the first line as a heading outside the code fence.
    assert "bad" not in message.splitlines()[0]
    assert _build_seconds(message) >= 0.2
    assert failures == [error]


def test_wait_in_the_loader_queue_is_not_counted(
    test_grr: GenomicResourceRepo,
    settings: SettingsWrapper,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    settings.PIPELINE_BUILD_WARN_SECONDS = 0.3
    release_first = threading.Event()
    first_started = threading.Event()

    def gated_build(
        raw: str,
        grr: GenomicResourceRepo,
        pipeline_id: str = "unknown",
    ) -> ThreadSafePipeline:
        if pipeline_id == "first":
            first_started.set()
            release_first.wait(timeout=30)
        return _real_build(raw, grr, pipeline_id)

    monkeypatch.setattr(
        LRUPipelineCache, "_load_pipeline_raw", staticmethod(gated_build))
    cache = LRUPipelineCache(test_grr, 4, load_workers=1)

    with caplog.at_level(logging.WARNING, logger=ZULIP_LOGGER_NAME):
        cache.put_pipeline("first", CONFIG)
        assert first_started.wait(timeout=30)
        cache.put_pipeline("second", CONFIG)
        # The second build waits in the queue longer than the setting.
        time.sleep(0.5)
        release_first.set()
        cache.get_pipeline_future("second").result(timeout=30)

    warnings = _zulip_warnings(caplog)
    assert not [m for m in warnings if "pipeline second " in m]
    assert [m for m in warnings if "pipeline first " in m]


def test_fast_build_with_the_default_setting_logs_no_warning(
    test_grr: GenomicResourceRepo,
    caplog: pytest.LogCaptureFixture,
) -> None:
    cache = LRUPipelineCache(test_grr, 2)

    with caplog.at_level(logging.DEBUG, logger=ZULIP_LOGGER_NAME):
        cache.put_pipeline("fast-pipeline", CONFIG)
        cache.get_pipeline_future("fast-pipeline").result(timeout=30)

    assert not [
        record for record in caplog.records
        if record.name == ZULIP_LOGGER_NAME
    ]


@pytest.mark.parametrize("limit", [0, -1])
def test_setting_of_zero_or_less_turns_the_warning_off(
    test_grr: GenomicResourceRepo,
    settings: SettingsWrapper,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    limit: float,
) -> None:
    settings.PIPELINE_BUILD_WARN_SECONDS = limit
    monkeypatch.setattr(
        LRUPipelineCache, "_load_pipeline_raw", _slow_build(0.2))
    cache = LRUPipelineCache(test_grr, 2)

    with caplog.at_level(logging.WARNING, logger=ZULIP_LOGGER_NAME):
        cache.put_pipeline("slow-pipeline", CONFIG)
        cache.get_pipeline_future("slow-pipeline").result(timeout=30)

    assert _zulip_warnings(caplog) == []
