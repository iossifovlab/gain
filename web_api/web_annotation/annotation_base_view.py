"""Module containing base view for annotation work."""
import gzip
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any, ClassVar, cast

import adrf.views
import yaml
from asgiref.sync import async_to_sync, sync_to_async
from channels.layers import get_channel_layer
from django.conf import settings
from django.core.files.uploadedfile import UploadedFile
from django.http import QueryDict
from gain import logging
from gain.annotation.annotation_config import AnnotationConfigurationError
from gain.annotation.annotation_pipeline import AnnotationPipeline
from gain.genomic_resources.implementations.annotation_pipeline_impl import (
    AnnotationPipelineImplementation,
)
from gain.genomic_resources.repository import GenomicResourceRepo
from gain.genomic_resources.repository_factory import (
    build_genomic_resource_repository,
)
from gain.utils.log_safety import escape_unsafe_characters
from rest_framework import views
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.request import MultiValueDict
from rest_framework.views import Request, Response

from web_annotation.executor import (
    TaskExecutor,
    ThreadedTaskExecutor,
)
from web_annotation.messages import JOB_QUOTA_EXCEEDED
from web_annotation.models import (
    AnonymousJob,
    BaseJob,
    BasePipeline,
    BaseUser,
    Job,
    TemporaryPipeline,
    User,
)
from web_annotation.pipeline_cache import (
    LRUPipelineCache,
    PipelineNotCached,
    ThreadSafePipeline,
)
from web_annotation.storage_paths import (
    INVALID_STORAGE_PATH,
    UnsafeStoragePathError,
    user_storage_dir,
)
from web_annotation.utils import (
    invalid_content_type_response,
    missing_upload_response,
)

logger = logging.getLogger(__name__)

# Built once at import. The repository memoises what it resolves and
# nothing here calls invalidate(), so this process never sees a GRR
# content change on disk: a GRR update needs a server restart.
GRR = build_genomic_resource_repository(file_name=settings.GRR_DEFINITION_PATH)


def format_config_error(exc: BaseException) -> str:
    """Render a pipeline-config build failure as a user-facing message.

    Single source of truth shared by the synchronous ``PipelineValidation``
    endpoint and the deferred-load failure path (#155). Known configuration
    errors carry their reason; anything else degrades to a bare message so
    internal exception text (e.g. server filesystem paths) is not leaked.
    """
    if isinstance(exc, (AnnotationConfigurationError, KeyError)):
        reason = str(exc)
        if reason:
            return f"Invalid configuration, reason: {reason}"
    return "Invalid configuration"


def get_grr_pipelines(grr: GenomicResourceRepo) -> dict[str, dict[str, str]]:
    """Return pipelines used for file annotation."""
    pipelines: dict[str, dict[str, str]] = {}
    for resource in grr.get_all_resources():
        if resource.get_type() == "annotation_pipeline":
            impl = AnnotationPipelineImplementation(resource)
            pipelines[resource.get_id()] = {
                "id": resource.get_id(),
                "content": impl.raw,
            }
    return pipelines


GRR_PIPELINES = get_grr_pipelines(GRR)


def count_input_variants(
    input_path: str, annotation_type: BaseJob.AnnotationType,
) -> int:
    """Count variant lines in an annotation input file."""
    path = Path(input_path)
    if not path.exists():
        return 0
    open_fn = gzip.open if str(input_path).endswith((".gz", ".bgz")) else open
    count = sum(
        1 for line in open_fn(str(input_path), "rt")
        if line.strip() and not line.startswith("#")
    )
    # Columnar input files have one header line not prefixed with '#'
    if annotation_type == BaseJob.AnnotationType.TABULAR:
        return max(0, count - 1)
    return count


def get_grr_genomes(grr: GenomicResourceRepo) -> list[str]:
    """Return pipelines used for file annotation."""
    return [
        resource.get_id()
        for resource in grr.get_all_resources()
        if resource.get_type() == "genome"
    ]


GRR_GENOMES = get_grr_genomes(GRR)

# What a user model's pipeline lookup raises for an id it cannot resolve:
# ``ValueError`` for a missing, unowned or non-integer id, and
# ``NotImplementedError`` from the anonymous user, who has no saved pipelines.
PIPELINE_LOOKUP_ERRORS = (ValueError, NotImplementedError)


class AnnotationMixin:
    """Shared annotation state + helpers for the sync and async base views.

    The cache and executors live on this mixin's class body so they are
    instantiated *once* and shared across BOTH ``AnnotationBaseView`` (sync,
    ``rest_framework.views.APIView``) and ``AsyncAnnotationBaseView`` (async,
    ``adrf.views.APIView``). A pipeline built through the async path is
    therefore visible to the sync path and vice-versa (single-shared-cache
    invariant -- see iossifovlab/gain#163).
    """

    lru_cache = LRUPipelineCache(
        GRR,
        settings.PIPELINES_CACHE_SIZE,
        idle_limit_seconds=settings.PIPELINE_IDLE_LIMIT_SECONDS,
        exempt_ids=GRR_PIPELINES,
    )

    JOB_EXECUTOR: TaskExecutor = ThreadedTaskExecutor(
            max_workers=settings.ANNOTATION_MAX_WORKERS,
            job_timeout=settings.ANNOTATION_TASK_TIMEOUT,
            thread_name_prefix="annotation-job")

    #: Dedicated bounded pool for *interactive* ``pipeline.annotate(...)`` calls
    #: from async views (#163). Kept separate from ``JOB_EXECUTOR`` (file-job
    #: annotation) and from asgiref's default ``sync_to_async`` thread pool, so
    #: a burst of single-allele annotates cannot starve file jobs or the shared
    #: ORM/auth thread. Same-pipeline annotates still serialize on the
    #: per-pipeline ``LoggedLock`` -- out of scope here.
    ANNOTATE_EXECUTOR: TaskExecutor = ThreadedTaskExecutor(
            max_workers=8,
            job_timeout=settings.ANNOTATION_TASK_TIMEOUT,
            thread_name_prefix="interactive-annotate")

    #: Dedicated bounded pool for the *anonymous* pipeline-validation builds
    #: (#659). Deliberately NOT ``ANNOTATE_EXECUTOR``: ``/api/pipelines/
    #: validate`` sets no ``authentication_classes`` and is reachable without
    #: a session, while the interactive-annotate pool serves an authenticated,
    #: quota'd endpoint. Sharing one pool would let unauthenticated traffic
    #: fill every worker and starve the endpoint that costs a user quota --
    #: precisely the shared-resource occupancy this issue removes from the
    #: sync-view thread, re-created one level down.
    #:
    #: The bound is the point: the synchronous view it replaces got a thread
    #: per concurrent request (Django's ASGI handler gives each request its
    #: own ``ThreadSensitiveContext``), so concurrency was whatever arrived.
    #: What one client can ask for is capped by the per-request bounds and
    #: the ``pipeline_validate`` throttle scope (#635); this caps what all of
    #: them together can occupy.
    #:
    #: The width is measured, not guessed -- see
    #: ``docs/659-validate-async-slo.md`` for the run. It sits at a knee, and
    #: the knee is sharp in one direction: at a 96-request burst the cheap
    #: endpoint's p95 is 6.1 ms at four workers, 5.6 ms at eight, 14.6 ms at
    #: sixteen and 78 ms at thirty-two, while burst wall time halves with
    #: each doubling (48.6 s / 24.4 s / 12.9 s / 7.2 s). Eight is where the
    #: cheap endpoint is cheapest AND the burst has already halved from four.
    #:
    #: Past it the trade inverts, and not because of core count (the host has
    #: 32): a validation build is Python-bound, so additional workers buy
    #: burst throughput by taking GIL time from the loop thread that serves
    #: every other request. Widening this pool spends the very thing the
    #: async conversion was for.
    VALIDATE_POOL_WORKERS: ClassVar[int] = 8

    VALIDATE_EXECUTOR: TaskExecutor = ThreadedTaskExecutor(
            max_workers=VALIDATE_POOL_WORKERS,
            job_timeout=settings.ANNOTATION_TASK_TIMEOUT,
            thread_name_prefix="pipeline-validate")

    tool_columns: ClassVar = [
        "col_chrom",
        "col_pos",
        "col_ref",
        "col_alt",
        "col_pos_beg",
        "col_pos_end",
        "col_cnv_type",
        "col_vcf_like",
        "col_variant",
        "col_location",
    ]

    def __init__(self) -> None:
        super().__init__()
        self._grr = GRR
        self.grr_pipelines = GRR_PIPELINES
        self.grr_genomes = GRR_GENOMES
        self.result_storage_dir = Path(settings.JOB_RESULT_STORAGE_DIR)
        channel_layer = get_channel_layer()
        assert channel_layer is not None
        self.channel_layer = channel_layer

    @staticmethod
    def throttles_apply(request: Request) -> bool:
        """Return whether the throttles of the view apply to ``request``.

        The throttles apply to each request, except to a request of an
        authenticated user who is unlimited.
        """
        return not (
            request.user.is_authenticated and request.user.is_unlimited
        )

    @property
    def grr(self) -> GenomicResourceRepo:
        """Return annotation GRR."""
        return self.get_grr()

    def get_grr(self) -> GenomicResourceRepo:
        """Return annotation GRR."""
        return self._grr

    def get_grr_definition(self) -> Path | None:
        """Return annotation GRR definition."""
        path = settings.GRR_DEFINITION_PATH
        if path is None:
            return path
        return Path(path)

    @staticmethod
    def _convert_size(filesize: str | int) -> int:
        """Convert a human readable filesize string to bytes."""
        if isinstance(filesize, int):
            return filesize
        filesize = filesize.upper()
        units: dict[str, int] = {
            "KB": 10**3, "MB": 10**6, "GB": 10**9, "TB": 10**12,
            "K": 10**3, "M": 10**6, "G": 10**9, "T": 10**12,
        }
        for unit, mult in units.items():
            if filesize.endswith(unit):
                return int(filesize.rstrip(f"{unit}")) * mult
        return int(filesize)

    def check_valid_upload_size(
        self,
        file: UploadedFile,
        user: User,
    ) -> bool:
        """Check if a file upload does not exceed the upload size limit."""
        if user.is_superuser or getattr(user, "is_unlimited", False):
            return True
        assert file.size is not None
        return file.size < self._convert_size(
            cast(str, settings.QUOTAS["filesize"]),
        )

    def _get_user_pipeline_yaml(
        self,
        user_pipeline: BasePipeline,
    ) -> str:
        return Path(user_pipeline.config_path).read_text(encoding="utf-8")

    def _notify_global_pipeline(
        self, pipeline_id: str, status: str, error: str | None = None,
    ) -> None:
        async_to_sync(self.channel_layer.group_send)(
            "global",
            {
                "type": "pipeline_status",
                "pipeline_id": pipeline_id,
                "status": status,
                "error": error,
            },
        )

    def _notify_user_pipeline(
        self, user: BaseUser, pipeline_id: str, status: str,
        error: str | None = None,
    ) -> None:
        group_id = user.get_socket_group()

        async_to_sync(self.channel_layer.group_send)(
            group_id,
            {
                "type": "pipeline_status",
                "pipeline_id": pipeline_id,
                "status": status,
                "error": error,
            },
        )

    def _notify_user_job(
        self, user: User, job_id: str, status: int,
    ) -> None:
        group_id = str(user.get_socket_group())

        async_to_sync(self.channel_layer.group_send)(
            group_id,
            {
                "type": "job_status",
                "job_id": job_id,
                "status": Job.Status(status).name.lower(),
            },
        )

    def put_pipeline(
        self, pipeline_id: str,
        user: BaseUser,
    ) -> None:
        """Load an annotation pipeline by ID and notify the user channel."""
        if pipeline_id in self.grr_pipelines:
            self.put_grr_pipeline(pipeline_id)
            return
        pipeline = user.get_temporary_pipeline(pipeline_id)
        force = pipeline is not None
        if pipeline is None:
            pipeline = user.get_pipeline(pipeline_id)
        self._put_pipeline_config(
            pipeline_id,
            self._get_user_pipeline_yaml(pipeline),
            partial(self._notify_user_pipeline, user),
            force=force,
        )

    def _check_pipeline_access(
        self, pipeline_id: str, user: BaseUser,
    ) -> None:
        """Raise a lookup error unless ``user`` may read ``pipeline_id``.

        The check resolves the source of the pipeline in the order of
        ``put_pipeline``, and it does not read the config or start a
        build. A GRR pipeline is public. A temporary pipeline belongs to
        the session that has its id. A saved pipeline goes through
        ``user.get_pipeline``, which checks the owner.

        The errors are those of ``PIPELINE_LOOKUP_ERRORS``, the same as the
        source resolution of ``put_pipeline`` raises on a cache miss.
        """
        if pipeline_id in self.grr_pipelines:
            return
        temporary = TemporaryPipeline.objects.filter(
            session_id=pipeline_id).exists()
        if not temporary:
            user.get_pipeline(pipeline_id)
        elif pipeline_id != user.session_id:
            raise ValueError("Session ID does not match user session!")

    def _check_pipeline_access_or_404(
        self, pipeline_id: str, user: BaseUser,
    ) -> None:
        """Run ``_check_pipeline_access``, and map a failure to 404."""
        try:
            self._check_pipeline_access(pipeline_id, user)
        except PIPELINE_LOOKUP_ERRORS as lookup_error:
            raise self._missing_pipeline_to_drf(
                pipeline_id) from lookup_error

    @staticmethod
    async def _arun_off_loop(
        func: Callable[[str, BaseUser], None],
        pipeline_id: str, user: BaseUser,
    ) -> None:
        """Run ``func`` via ``sync_to_async``, and raise its error here.

        An exception that leaves ``sync_to_async`` makes a reference cycle:
        the frame of asgiref holds the future, the future holds the
        exception, and the traceback holds the frame. The cycle keeps
        ``func``, its view and its user (iossifovlab/gain#2810). So the
        worker thread hands the exception over in a list, and the ``pop``
        leaves no frame that holds it.

        A cancelled request leaves before the worker thread ends, and then
        nothing takes the exception. The frame of ``run`` holds the list,
        so an exception that stays there makes a cycle too. The two sides
        both empty the list: this method after it sets ``abandoned``, and
        ``run`` when it finds ``abandoned`` set after its append. In each
        order of the two, one of them runs last and leaves the list empty.
        """
        errors: list[Exception] = []
        abandoned = False

        def run() -> None:
            try:
                func(pipeline_id, user)
            except Exception as error:  # ruff: ignore[blind-except]
                errors.append(error)
                if abandoned:
                    errors.clear()

        try:
            await sync_to_async(run)()
            if errors:
                raise errors.pop()
        finally:
            abandoned = True
            errors.clear()

    async def _acheck_pipeline_access_or_404(
        self, pipeline_id: str, user: BaseUser,
    ) -> None:
        """Async ``_check_pipeline_access_or_404``, run off the loop.

        The check runs ORM queries, which raise on the loop thread.
        """
        await self._arun_off_loop(
            self._check_pipeline_access_or_404, pipeline_id, user)

    def put_grr_pipeline(self, pipeline_id: str) -> None:
        """Load a GRR pipeline by ID and notify the global channel.

        Submits the build to the shared ``lru_cache`` and returns without
        waiting for it; a pipeline already cached with the same config is
        not rebuilt.
        """
        self._put_pipeline_config(
            pipeline_id,
            self.grr_pipelines[pipeline_id]["content"],
            self._notify_global_pipeline,
        )

    def _put_pipeline_config(
        self,
        pipeline_id: str,
        pipeline_config: str,
        notify_function: Callable[..., None],
        *,
        force: bool = False,
    ) -> None:
        def begin_load_callback() -> None:
            notify_function(pipeline_id, "loading")

        def finish_load_callback() -> None:
            notify_function(pipeline_id, "loaded")

        def fail_load_callback(exc: BaseException) -> None:
            # Resource-resolving validation is deferred to this background
            # load (#150 H1), so a build failure here is the user's first and
            # only signal that the config is bad -- surface it with an
            # actionable reason (#155) instead of a bare status that is
            # indistinguishable from a delete.
            # ``exc`` is a build failure that can interpolate the caller's
            # config text; this WARNING lands in the same file sink as the
            # executor's ERROR, so escape it too (iossifovlab/gain#655).
            logger.warning(
                "background load of pipeline %s failed: %s",
                pipeline_id, escape_unsafe_characters(str(exc)))
            notify_function(pipeline_id, "failed", error=format_config_error(
                exc))

        def delete_callback(*_args: Any) -> None:
            notify_function(pipeline_id, "unloaded")

        self.lru_cache.put_pipeline(
            pipeline_id,
            pipeline_config,
            begin_load_callback=begin_load_callback,
            finish_load_callback=finish_load_callback,
            fail_load_callback=fail_load_callback,
            delete_callback=delete_callback,
            force=force,
        )

    #: Bounded number of reload-on-miss attempts in ``get_pipeline``. Caps
    #: the retry loop so a genuinely-missing pipeline still raises (4xx) and
    #: cache thrash cannot spin forever.
    GET_PIPELINE_MAX_ATTEMPTS: ClassVar[int] = 3

    @staticmethod
    def _build_error_to_drf(build_error: BaseException) -> ValidationError:
        """Return a DRF 400 for a deferred build failure.

        Shared by the sync ``get_pipeline`` and the async ``aget_pipeline`` so
        the two cannot drift. Validation is deferred to the background load
        (#150 H1), so an unbuildable saved pipeline first fails here; retrying
        is futile (the config is deterministically unbuildable), so surface a
        4xx client error instead of letting it escape as a 500. Returns the
        exception so the caller can ``raise ... from`` with the original cause.

        The client message goes through ``format_config_error``, so only the
        text of a known configuration error reaches the client. The text of
        any other exception (an ``OSError`` path, a GRR error) stays in the
        log (iossifovlab/gain#2108).
        """
        # Escaped for the same reason as the deferred-load WARNING: this
        # replays on every later fetch of an unbuildable saved pipeline, so
        # one forged config would forge a record per fetch otherwise
        # (iossifovlab/gain#655).
        logger.warning(
            "pipeline failed to build: %s",
            escape_unsafe_characters(str(build_error)))
        return ValidationError(
            "Pipeline could not be loaded: "
            f"{format_config_error(build_error)}")

    @staticmethod
    def _missing_pipeline_to_drf(pipeline_id: str) -> NotFound:
        """Return a DRF 404 for a genuinely-missing pipeline.

        Shared by the sync and async pipeline getters. After the reload bound
        is exhausted (or source resolution fails) the pipeline is genuinely not
        available; surface a 404 (via DRF) instead of re-raising the bare
        cache-miss as a 500.
        """
        return NotFound(f"Pipeline {pipeline_id} could not be loaded")

    def _log_cache_miss(self, pipeline_id: str, attempt: int) -> None:
        """Log the miss of the 0-based ``attempt`` of a pipeline getter."""
        logger.warning(
            "pipeline %s missed in cache on attempt %d/%d; "
            "reloading and retrying",
            pipeline_id, attempt + 1, self.GET_PIPELINE_MAX_ATTEMPTS,
        )

    def get_pipeline(
        self, pipeline_id: str, user: BaseUser,
    ) -> ThreadSafePipeline:
        """Get an annotation pipeline by id, reloading on a cache-miss.

        Pinning in ``LRUPipelineCache`` prevents *capacity-driven* eviction of
        an in-flight pipeline (#140), but residual removal windows remain: the
        check-then-act gap between ``has_pipeline``/``put_pipeline`` here and
        the pin taken inside ``lru_cache.get_pipeline``, or a force/config
        reload of the same id. Any of those surfaces a
        ``ValueError`` cache-miss from the cache.

        Recover by re-loading from the same source the view would normally use
        (``put_pipeline`` -> GRR / user pipeline) and retrying, up to
        ``GET_PIPELINE_MAX_ATTEMPTS``. The reload/put goes through the existing
        locked cache methods and the await inside ``lru_cache.get_pipeline``
        stays lockless, so thread-safety is preserved and no new lock is held
        across the await. After the bound is exhausted the original
        ``ValueError`` is re-raised so a genuinely-missing pipeline still 4xx's.
        """
        # Known sync/async divergence: the async path resolves through
        # ``_put_pipeline_or_404``, mapping a missing-pipeline source-
        # resolution failure (``ValueError``/``NotImplementedError``) to 404 --
        # the target behavior. This sync path calls ``put_pipeline`` bare, so
        # the same ``ValueError`` escapes as a 500. This is left unchanged in
        # #163 to avoid altering existing sync callers; 404 is the eventual
        # goal (``LoadPipeline`` already uses the helper, #1666).
        last_error: PipelineNotCached | None = None
        try:
            for attempt in range(self.GET_PIPELINE_MAX_ATTEMPTS):
                if self.lru_cache.has_pipeline(pipeline_id):
                    self._check_pipeline_access(pipeline_id, user)
                else:
                    self.put_pipeline(pipeline_id, user)
                try:
                    return self.lru_cache.get_pipeline(pipeline_id)
                except PipelineNotCached as error:
                    # The entry vanished between put and the cache's pin
                    # (residual eviction window), or was force-reloaded while
                    # we awaited. Reload from source and retry rather than
                    # emit a spurious 4xx for a pipeline that is actually
                    # available.
                    last_error = error
                    self._log_cache_miss(pipeline_id, attempt)
                except Exception as build_error:
                    # The deferred background build itself failed
                    # (missing/invalid resource, bad config -- the annotation
                    # factory raises these as
                    # ValueError/AnnotationConfigurationError/etc, distinct
                    # from the PipelineNotCached cache-miss above).
                    #
                    # The cache keeps this exception object and raises it
                    # for each request, and each raise adds the frames of
                    # the request to its traceback. Without the reset the
                    # cache holds the view and the callers of every request
                    # (iossifovlab/gain#2810).
                    build_error.with_traceback(None)
                    raise self._build_error_to_drf(
                        build_error) from build_error
                # Outside the ``except`` block: asgiref stores the active
                # exception in a frame of its own, which makes a cycle.
                self.put_pipeline(pipeline_id, user)
            # Exhausted the reload-on-miss bound: the pipeline is genuinely
            # not available.
            raise self._missing_pipeline_to_drf(pipeline_id) from last_error
        finally:
            # The traceback of the miss holds this frame. Without the reset
            # the frame holds the miss, and the cycle keeps the pipeline, the
            # view and the frames of the callers (iossifovlab/gain#2810).
            last_error = None

    async def aget_pipeline(
        self, pipeline_id: str, user: BaseUser,
    ) -> ThreadSafePipeline:
        """Async mirror of ``get_pipeline``: await the build off the loop.

        The reload-on-miss orchestration matches the sync version exactly (same
        bound, same ``ValidationError``/``NotFound`` mapping via the shared
        helpers). Two things must stay off the event-loop thread:

        * ``put_pipeline`` -- it fires channel callbacks that call
          ``async_to_sync(...)``, which RAISES if run on the loop thread; it is
          invoked via ``sync_to_async`` so its ``async_to_sync`` stays legal on
          a worker thread.
        * the GRR build wait -- delegated to ``lru_cache.aget_pipeline``, which
          awaits the shared build future via ``await_build``.

        The pin/unpin and ``has_pipeline`` bookkeeping inside the cache are
        microsecond lock operations and stay on the loop thread.
        """
        return await self._aget_pipeline(pipeline_id, user, checked=False)

    async def _aget_pipeline(
        self, pipeline_id: str, user: BaseUser, *, checked: bool,
    ) -> ThreadSafePipeline:
        """Run ``aget_pipeline``; skip the hit check if ``checked``.

        A caller that has already run the access check of the user for
        this request passes ``checked=True``.
        """
        last_error: PipelineNotCached | None = None
        try:
            for attempt in range(self.GET_PIPELINE_MAX_ATTEMPTS):
                if self.lru_cache.has_pipeline(pipeline_id):
                    if not checked:
                        await self._acheck_pipeline_access_or_404(
                            pipeline_id, user)
                else:
                    await self._aput_pipeline_or_404(pipeline_id, user)
                try:
                    return await self.lru_cache.aget_pipeline(pipeline_id)
                except PipelineNotCached as error:
                    last_error = error
                    self._log_cache_miss(pipeline_id, attempt)
                except Exception as build_error:  # pylint: disable=broad-except
                    # Drop the traceback, as in ``get_pipeline``.
                    build_error.with_traceback(None)
                    raise self._build_error_to_drf(
                        build_error) from build_error
                # Outside the ``except`` block, as in ``get_pipeline``.
                await self._aput_pipeline_or_404(pipeline_id, user)
            raise self._missing_pipeline_to_drf(pipeline_id) from last_error
        finally:
            # Break the cycle of the miss and this frame, as in
            # ``get_pipeline``.
            last_error = None

    async def aget_pipeline_if_loaded(
        self, pipeline_id: str, user: BaseUser,
    ) -> ThreadSafePipeline | None:
        """Start the build of the pipeline if needed, and never wait for it.

        Returns the pipeline when its build has ended, and ``None`` while
        the build runs. A failed build raises the 400 of ``aget_pipeline``,
        and a pipeline that does not exist raises its 404. A cancelled build
        in the cache is unloaded and a new build starts, so the pipeline
        does not stay in the loading state for ever.

        The state comes from ``has_pipeline``, ``is_pipeline_loaded`` and
        ``get_pipeline_error`` of the cache, the same source as the
        ``pipeline_status`` frames of the websocket consumer.

        ``unload_if_cancelled`` runs via ``sync_to_async``: the unload fires
        the delete callback, whose ``async_to_sync`` raises on the loop
        thread.

        The access check of the user runs first, on every request, so a
        request that fails it gets the 404 of a missing pipeline and
        changes nothing in the cache. The check does not depend on what
        the cache holds, so an entry that appears during the request
        cannot skip it.
        """
        cache = self.lru_cache
        await self._acheck_pipeline_access_or_404(pipeline_id, user)
        unloaded = await sync_to_async(cache.unload_if_cancelled)(pipeline_id)
        if unloaded or not cache.has_pipeline(pipeline_id):
            await self._aput_pipeline_or_404(pipeline_id, user)
        if cache.is_pipeline_loaded(pipeline_id):
            return await self._aget_pipeline(
                pipeline_id, user, checked=True)
        build_error = cache.get_pipeline_error(pipeline_id)
        if build_error is not None:
            raise self._build_error_to_drf(build_error) from build_error
        return None

    def _put_pipeline_or_404(
        self, pipeline_id: str, user: BaseUser,
    ) -> None:
        """Resolve + schedule a build via ``put_pipeline``, or raise 404.

        Source resolution (GRR / user-pipeline lookup) happens here, before
        the build. A pipeline id that resolves to nothing raises a lookup error
        (``ValueError`` from the user models'
        ``get_pipeline``/``get_temporary_pipeline`` ``.filter().first()`` miss,
        or ``NotImplementedError`` from the anonymous user) -- that is a
        genuinely-missing pipeline, mapped to 404, distinct from a build
        failure (400). The user models resolve pipelines via ``.filter(
        ...).first()`` + ``ValueError`` (never ``.get()``), so ``DoesNotExist``
        / ``ObjectDoesNotExist`` is not reachable here and is deliberately
        absent from the catch tuple -- catching it would only mask unrelated
        errors as 404. Note the missing-config-file case (``FileNotFoundError``,
        an ``OSError`` from ``_get_user_pipeline_yaml``) is intentionally *not*
        caught, so a present-row/missing-file stays a 500.
        """
        try:
            self.put_pipeline(pipeline_id, user)
        except PIPELINE_LOOKUP_ERRORS as lookup_error:
            raise self._missing_pipeline_to_drf(
                pipeline_id) from lookup_error

    async def _aput_pipeline_or_404(
        self, pipeline_id: str, user: BaseUser,
    ) -> None:
        """Async ``_put_pipeline_or_404``, run off the loop.

        ``put_pipeline`` runs via ``sync_to_async`` so its ``async_to_sync``
        channel callbacks stay legal on a worker thread.
        """
        await self._arun_off_loop(
            self._put_pipeline_or_404, pipeline_id, user)

    def get_genome(self, data: QueryDict) -> str:
        """Get genome from a request; an empty field means no genome.

        ``_validate_request`` refuses an unknown genome first. The
        ``NotFound`` here keeps a caller that skips it on a 404.
        """
        genome = data.get("genome")
        if not genome:
            return ""
        if genome not in GRR_GENOMES:
            raise NotFound("Genome is not a valid option!")
        return genome

    def _save_annotation_config(
        self,
        request: Request,
        config_path: Path,
    ) -> Response | AnnotationPipeline:
        assert isinstance(request.data, QueryDict)
        assert isinstance(request.FILES, MultiValueDict)
        if "pipeline_id" not in request.data:
            raise ValueError("Pipeline id not provided!")
        try:
            pipeline_id = request.data["pipeline_id"]
            if not isinstance(pipeline_id, str):
                raise TypeError("Pipeline id is not a string!")  # ruff: ignore[raise-within-try]
            pipeline = self.get_pipeline(pipeline_id, request.user)
            if pipeline is None:
                raise KeyError(f"Pipeline {pipeline_id} not found!")
        except (*PIPELINE_LOOKUP_ERRORS, TypeError) as e:
            return Response(
                {"reason": str(e)},
                status=views.status.HTTP_400_BAD_REQUEST,
            )

        try:
            config_path.parent.mkdir(parents=True, exist_ok=True)
            config_path.write_text(yaml.safe_dump(
                pipeline.raw, sort_keys=False))
        except OSError:
            logger.exception("Could not write config file")
            return Response(
                {"reason": "Could not write file!"},
                status=views.status.HTTP_500_INTERNAL_SERVER_ERROR,
            )
        return pipeline

    def _save_input_file(
        self,
        request: Request,
        input_path: Path,
    ) -> None:
        assert isinstance(request.data, QueryDict)
        assert isinstance(request.FILES, MultiValueDict)
        uploaded_file = request.FILES["data"]
        assert isinstance(uploaded_file, UploadedFile)

        input_path.parent.mkdir(parents=True, exist_ok=True)
        input_path.write_bytes(uploaded_file.read())

    def _cleanup(self, job_name: int, folder_name: str) -> None:
        """Cleanup the files of a failed job.

        Deletes nothing when ``folder_name`` does not name a folder inside
        each storage root.
        """
        try:
            input_dir, config_dir, result_dir = (
                user_storage_dir(root, folder_name)
                for root in (
                    settings.JOB_INPUT_STORAGE_DIR,
                    settings.ANNOTATION_CONFIG_STORAGE_DIR,
                    settings.JOB_RESULT_STORAGE_DIR,
                )
            )
        except UnsafeStoragePathError:
            logger.warning("Refused to clean up job %s files", job_name)
            return
        data_filename = f"data-{job_name}"
        for in_file in input_dir.glob(f"{data_filename}*"):
            in_file.unlink(missing_ok=True)
        (config_dir / f"config-{job_name}.yaml").unlink(missing_ok=True)
        for out_file in result_dir.glob(f"{data_filename}*"):
            out_file.unlink(missing_ok=True)

    def user_result_dir(self, user: BaseUser) -> Path:
        """Return the folder of ``user`` under the job result root.

        Raises
        ------
        UnsafeStoragePathError
            When the folder does not resolve inside the job result root.
        """
        return user_storage_dir(self.result_storage_dir, user.identifier)

    def _validate_request(self, request: Request) -> Response | None:
        """Validate the request for creating a job."""
        assert isinstance(request.user, BaseUser)
        if not request.user.is_unlimited:
            if not request.user.can_create():
                return Response(
                    {"reason": "Daily job limit reached!"},
                    status=views.status.HTTP_403_FORBIDDEN,
                )
            quota = request.user.get_quota()
            if not quota.check_job_quota():
                return Response(
                    {"reason": JOB_QUOTA_EXCEEDED},
                    status=views.status.HTTP_403_FORBIDDEN,
                )
        if not request.content_type.startswith("multipart/form-data"):
            return invalid_content_type_response()

        assert request.data is not None
        assert isinstance(request.data, QueryDict)
        assert isinstance(request.FILES, MultiValueDict)

        genome = request.data.get("genome")

        if genome and genome not in GRR_GENOMES:
            return Response(
                {"reason": f"Genome {genome} is not a valid option!"},
                status=views.status.HTTP_404_NOT_FOUND,
            )

        if "data" not in request.FILES:
            return missing_upload_response("data")

        return None

    def _basic_file_extension(self, file: UploadedFile, separator: str) -> str:
        assert file.name is not None

        if separator == "\t":
            return ".tsv"
        if separator == ",":
            return ".csv"
        if file.name.find(".vcf") > 0:
            return ".vcf"
        return ".txt"

    def _file_extension(self, request: Request) -> str:
        assert isinstance(request.data, QueryDict)
        assert isinstance(request.FILES, MultiValueDict)

        uploaded_file = request.FILES["data"]
        assert isinstance(uploaded_file, UploadedFile)
        assert uploaded_file.name is not None
        separator = request.data.get("separator")
        ext = self._basic_file_extension(uploaded_file, cast(str, separator))

        if uploaded_file.name.endswith(".gz"):
            ext = f"{ext}.gz"
        if uploaded_file.name.endswith(".bgz"):
            ext = f"{ext}.bgz"

        return ext

    def get_config_path(self, job_name: int, user: User) -> Path:
        """Return the annotation config path of a job of ``user``.

        Raises
        ------
        UnsafeStoragePathError
            When the folder of ``user`` does not resolve inside the
            annotation config root.
        """
        config_filename = f"config-{job_name}.yaml"
        return user_storage_dir(
            settings.ANNOTATION_CONFIG_STORAGE_DIR, user.identifier,
        ) / config_filename

    def _create_job(
        self,
        request: Request,
        annotation_type: BaseJob.AnnotationType,
    ) -> Response | tuple[int, AnnotationPipeline, Job | AnonymousJob]:
        validation_response = self._validate_request(request)
        if validation_response is not None:
            return validation_response

        assert request.data is not None
        assert isinstance(request.data, QueryDict)
        assert isinstance(request.FILES, MultiValueDict)

        reference_genome = self.get_genome(request.data)

        try:
            input_dir, result_dir = (
                user_storage_dir(root, request.user.identifier)
                for root in (
                    settings.JOB_INPUT_STORAGE_DIR,
                    settings.JOB_RESULT_STORAGE_DIR,
                )
            )
            job_name = request.user.generate_job_name()
            config_path = self.get_config_path(job_name, request.user)
        except UnsafeStoragePathError:
            return Response(
                {"reason": INVALID_STORAGE_PATH},
                status=views.status.HTTP_400_BAD_REQUEST,
            )

        save_response_or_pipeline = self._save_annotation_config(
            request, config_path)
        if isinstance(save_response_or_pipeline, Response):
            return save_response_or_pipeline
        pipeline = save_response_or_pipeline

        uploaded_file = request.FILES["data"]
        assert isinstance(uploaded_file, UploadedFile)
        if not self.check_valid_upload_size(uploaded_file, request.user):
            return Response(
                status=views.status.HTTP_413_REQUEST_ENTITY_TOO_LARGE)

        file_ext = self._file_extension(request)

        data_filename = f"data-{job_name}{file_ext}"
        input_path = input_dir / data_filename

        try:
            self._save_input_file(request, input_path)
        except OSError:
            logger.exception("Could not write input file")

            self._cleanup(job_name, request.user.identifier)
            return Response(
                {"reason": "File could not be identified"},
                status=views.status.HTTP_400_BAD_REQUEST,
            )

        result_filename = f"result-{job_name}{file_ext}"
        result_path = result_dir / result_filename
        result_path.parent.mkdir(parents=True, exist_ok=True)

        job_size = (
            input_path.stat().st_size + config_path.stat().st_size
        )

        job = request.user.create_job(
            name=job_name,
            input_path=input_path,
            config_path=config_path,
            result_path=result_path,
            reference_genome=reference_genome,
            annotation_type=annotation_type,
            disk_size=job_size,
        )
        return (job_name, pipeline, job)


class AnnotationBaseView(AnnotationMixin, views.APIView):
    """Synchronous base view for views which access annotation resources.

    Dispatch is unchanged from the original ``rest_framework.views.APIView``;
    every existing sync view keeps working untouched. Shared cache/executors
    and helpers come from ``AnnotationMixin``.
    """

    def check_throttles(self, request: Request) -> None:
        """Check the throttles only when they apply to ``request``."""
        if self.throttles_apply(request):
            super().check_throttles(request)


class AsyncAnnotationBaseView(AnnotationMixin, adrf.views.APIView):
    """Async base view (``adrf``) for read views that await the GRR build.

    ``adrf`` picks the sync-vs-async dispatch per view via ``view_is_async``
    (true iff *all* handlers are coroutines); converted views must expose ONLY
    async handlers. Shares the same cache/executors as ``AnnotationBaseView``
    via ``AnnotationMixin`` -- see the single-shared-cache invariant.
    """

    def check_throttles(self, request: Request) -> None:
        """Check the throttles only when they apply to ``request``."""
        if self.throttles_apply(request):
            super().check_throttles(request)


def prewarm_grr_pipelines() -> None:
    """Submit a build of every GRR pipeline to the shared pipeline cache.

    Returns without waiting for the builds. A later request for one of these
    pipelines waits on the build already in flight rather than starting its
    own. Call it outside a running event loop: submitting a build notifies
    the global channel group through ``async_to_sync``.

    Never raises: an error while submitting a pipeline is logged and the
    next pipeline is tried; a build that fails is logged by the cache's
    failure callback and left in its failed state.
    """
    mixin = AnnotationMixin()
    for pipeline_id in mixin.grr_pipelines:
        try:
            mixin.put_grr_pipeline(pipeline_id)
        except Exception:
            logger.exception("prewarm failed for GRR pipeline %s", pipeline_id)
