# pylint: disable=W0621,C0114,C0116,W0212,W0613
# ruff: file-ignore[private-member-access]
import logging
import re
from collections.abc import Callable, Generator, Iterable

import pytest
import pytest_mock

# Not used here: the import starts the BLAS thread pool of SciPy before the
# memory guard measures ``VmData``. Otherwise the first test module that
# imports SciPy pays for the pool out of its own budget (ADR 0028, #2799).
import scipy.linalg  # ruff: ignore[unused-import]
from gain.gene_scores import gene_scores
from gain.gene_sets import gene_set
from gain.genomic_resources import fsspec_protocol, liftover_chain
from gain.genomic_resources import testing as grr_testing
from gain.genomic_resources.gene_models import gene_models_factory
from gain.genomic_resources.genomic_context import (
    get_genomic_context,
)
from gain.genomic_resources.genomic_context_base import GenomicContext
from gain.genomic_resources.resource_types import (
    LEGACY_VOCABULARY_REMOVAL_RELEASE,
    reset_deprecation_notices,
)


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--enable-http-testing", "--http",
        dest="enable_http",
        action="store_true",
        default=False,
        help="enable HTTP unit testing")

    parser.addoption(
        "--enable-s3-testing", "--s3",
        dest="enable_s3",
        action="store_true",
        default=False,
        help="enable S3 unit testing")

    parser.addoption(
        "--enable-process-pool", "--pp",
        dest="enable_pp",
        action="store_true",
        default=False,
        help="enable process pool unit testing")


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    if "grr_scheme" in metafunc.fixturenames:
        _generate_grr_schemes_fixtures(metafunc)


ALL_GRR_SCHEMES = frozenset({"file", "inmemory", "http", "s3"})

# The schemes that cost nothing to run, and so are always available.
FREE_GRR_SCHEMES = frozenset({"file", "inmemory"})


def grr_schemes_for_marks(
    mark_names: Iterable[str],
    *,
    enable_s3: bool = False,
    enable_http: bool = False,
) -> list[str]:
    """Return the GRR schemes to parametrize over, in a defined order.

    The selection itself is set arithmetic, but the result is handed to
    ``metafunc.parametrize``, and pytest-xdist compares the *ordered* list of
    collected test IDs across workers. Iteration order of a ``set`` of ``str``
    follows the strings' hashes, which CPython randomizes per process, so
    every worker would order the parametrized IDs differently and the run
    would abort at collection. Sorting here is what makes collection order
    seed-independent.
    """
    schemes = set(FREE_GRR_SCHEMES)
    if enable_s3:
        schemes.add("s3")
    if enable_http:
        schemes.add("http")

    marked_schemes = {
        name[4:] for name in mark_names if name.startswith("grr_")
    }
    if "local" in marked_schemes:
        marked_schemes |= FREE_GRR_SCHEMES
    if "rw" in marked_schemes:
        marked_schemes.add("file")
        marked_schemes.add("s3")
        marked_schemes.add("inmemory")
    if "full" in marked_schemes:
        marked_schemes.add("file")
        marked_schemes.add("s3")
    if "tabix" in marked_schemes:
        marked_schemes.add("file")
        marked_schemes.add("s3")
        marked_schemes.add("http")

    marked_schemes = marked_schemes & ALL_GRR_SCHEMES
    if marked_schemes:
        schemes = schemes & marked_schemes

    return sorted(schemes)


def _generate_grr_schemes_fixtures(metafunc: pytest.Metafunc) -> None:
    mark_names = [
        mark.name
        for mark in getattr(
            getattr(metafunc, "function", None), "pytestmark", [])
    ]
    metafunc.parametrize(
        "grr_scheme",
        grr_schemes_for_marks(
            mark_names,
            enable_s3=metafunc.config.getoption("enable_s3"),
            enable_http=metafunc.config.getoption("enable_http"),
        ),
        scope="module")


@pytest.fixture(autouse=True)
def clean_genomic_context(
    mocker: pytest_mock.MockerFixture,
) -> None:
    mocker.patch(
        "gain.genomic_resources.genomic_context._REGISTERED_CONTEXTS",
        [])


def _names_a_path_under(root: str) -> Callable[[object], bool]:
    """Return whether a memo key names ``root`` or a path below it."""
    pattern = re.compile(re.escape(root) + r"(?=/|$)")

    def under(key: object) -> bool:
        parts = key if isinstance(key, tuple) else (key,)
        return any(
            isinstance(part, str) and pattern.search(part) is not None
            for part in parts)

    return under


@pytest.fixture(autouse=True)
def forget_what_was_built_under_tmp_path(
    request: pytest.FixtureRequest,
) -> Generator[None, None, None]:
    """Evict the memoised objects built over this test's ``tmp_path``.

    ``tmp_path_retention_policy = failed`` deletes the ``tmp_path`` of a
    passed test at its teardown, so the next test whose name truncates to
    the same prefix gets the very same path. The process-wide memos -- the
    fsspec protocols, the faulty-protocol roots and the resource factories
    -- are keyed on that path, and would hand the next test the object the
    previous one built over a directory that no longer exists.
    """
    yield
    tmp_path = request.node.funcargs.get("tmp_path")
    if tmp_path is None:
        return
    under = _names_a_path_under(str(tmp_path))

    with fsspec_protocol._FSSPEC_PROTOCOLS_GUARD:
        for key in [k for k in fsspec_protocol._FSSPEC_PROTOCOLS if under(k)]:
            del fsspec_protocol._FSSPEC_PROTOCOLS[key]
    roots = grr_testing._FAULTY_TEST_PROTOCOL_ROOTS
    roots.difference_update({root for root in roots if under(root)})
    for memo in (
            gene_models_factory._FILE_CACHE,
            gene_models_factory._RESOURCE_CACHE,
            gene_set._FILE_CACHE,
            gene_set._RESOURCE_CACHE,
            gene_scores._INMEMORY_CACHE,
            liftover_chain._INMEMORY_CACHE):
        memo.discard(under)


@pytest.fixture(autouse=True)
def clean_deprecation_notices() -> None:
    """Forget which deprecation warnings this worker already announced.

    ``warn_deprecated_spelling`` and ``warn_retired_config_key`` announce
    each distinct message once per process, so that a repository-wide
    statistics sweep names an offending resource once rather than once per
    region task.  That set outlives a test, so without this every "the
    legacy spelling warns" assertion would depend on whether an earlier test
    in the same worker consumed it -- and would pass or fail differently
    under ``-p no:randomly`` or ``-n``.
    """
    reset_deprecation_notices()


LEGACY_VOCABULARY_MARKER = "legacy_vocabulary"

_LEGACY_NOTICE_SENTENCE = \
    f"stops being accepted in GAIn {LEGACY_VOCABULARY_REMOVAL_RELEASE}"


class _DeprecationNoticeRecorder(logging.Handler):
    """Collect the legacy-vocabulary deprecation notices of one test.

    Recognises a notice by the sentence naming its removal release, which
    every one of them carries by construction -- ``warn_deprecated_spelling``
    and ``warn_retired_config_key`` render it into the message, and a notice
    that did not say when the spelling stops being accepted would be a
    defect in its own right.  The whole sentence rather than the bare
    release: the allele-multiplicity warning names the same release as the
    one that enforces it, and is no legacy-vocabulary notice.
    """

    def __init__(self) -> None:
        super().__init__(level=logging.WARNING)
        self.notices: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        message = record.getMessage()
        if _LEGACY_NOTICE_SENTENCE in message:
            self.notices.append(message)


@pytest.fixture(autouse=True)
def deprecation_notices_are_owned(
    request: pytest.FixtureRequest,
) -> Generator[None, None, None]:
    """Fail a test that emits a deprecation notice without owning one.

    The point of gain#538 is that a legacy spelling is announced to the
    person who wrote it.  A suite whose own fixtures declare the legacy
    spelling out of habit turns that announcement into background noise:
    the notices scroll past in CI naming resources nobody can migrate,
    because they exist only inside a test.

    So a test that provokes a notice must say so, with
    ``@pytest.mark.legacy_vocabulary``.  Everything else must use the
    preferred spellings; if this fixture fails a test, the fix is almost
    always to modernise that test's fixture, not to add the marker.
    """
    # caplog.at_level(ERROR) raises the root level and hides the WARNING this
    # recorder needs, so an unmarked legacy spelling passes. Assert on
    # caplog.text without at_level.
    recorder = _DeprecationNoticeRecorder()
    root_logger = logging.getLogger()
    root_logger.addHandler(recorder)
    try:
        yield
    finally:
        root_logger.removeHandler(recorder)

    if not recorder.notices:
        return
    if request.node.get_closest_marker(LEGACY_VOCABULARY_MARKER) is not None:
        return
    pytest.fail(
        "emitted a legacy-vocabulary deprecation notice without being "
        f"marked '{LEGACY_VOCABULARY_MARKER}'; use the preferred spelling "
        "in this test's configuration, or mark the test if it exists to "
        "exercise the legacy half:\n  "
        + "\n  ".join(recorder.notices))


@pytest.fixture(autouse=True)
def restore_logger_levels() -> Generator[None, None, None]:
    """Restore the level of the root and every named logger afterwards.

    Every in-process CLI run goes through ``VerbosityConfiguration.set``,
    which applies ``-v`` to the root and caps third-party loggers; none
    of that may leak into the tests that follow on the same worker.
    """
    def loggers() -> list[logging.Logger]:
        return [
            lg for lg in (
                logging.getLogger(),
                *logging.Logger.manager.loggerDict.values())
            if isinstance(lg, logging.Logger)
        ]

    levels = {lg: lg.level for lg in loggers()}
    yield
    for lg in loggers():
        level = levels.get(lg, logging.NOTSET)
        if lg.level != level:
            lg.setLevel(level)


@pytest.fixture
def clean_genomic_context_providers(
    mocker: pytest_mock.MockerFixture,
) -> None:
    mocker.patch(
        "gain.genomic_resources.genomic_context._REGISTERED_CONTEXT_PROVIDERS",
        [])


@pytest.fixture
def context_fixture(
    mocker: pytest_mock.MockerFixture,
) -> GenomicContext:
    mocker.patch(
        "gain.genomic_resources.genomic_context._REGISTERED_CONTEXT_PROVIDERS",
        [])
    mocker.patch(
        "gain.genomic_resources.genomic_context._REGISTERED_CONTEXTS",
        [])
    context = get_genomic_context()
    assert context is not None
    return context
