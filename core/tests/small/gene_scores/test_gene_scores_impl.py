# pylint: disable=W0621,C0114,C0116,W0212,W0613,C0415
import json
import pathlib
import textwrap
from typing import Any

import pytest
from gain.gene_scores.gene_scores import (
    GeneScoreDef,
    build_gene_score_from_resource,
)
from gain.gene_scores.implementations.gene_scores_impl import (
    GeneScoreImplementation,
)
from gain.genomic_resources.cli import cli_manage
from gain.genomic_resources.genomic_scores import build_score_from_resource
from gain.genomic_resources.histogram import (
    CategoricalHistogram,
    NullHistogram,
    NullHistogramConfig,
    NumberHistogram,
)
from gain.genomic_resources.repository import (
    GenomicResource,
    GenomicResourceRepo,
)
from gain.genomic_resources.repository_ids import GR_CONF_FILE_NAME
from gain.genomic_resources.resource_errors import MalformedResourceError
from gain.genomic_resources.testing import (
    build_filesystem_test_repository,
    build_inmemory_test_repository,
    setup_directories,
)
from gain.genomic_resources.testing.builders import a_grr
from gain.genomic_resources.testing.gene_score_builder import a_gene_score
from gain.task_graph.graph import TaskDesc

from tests.small.genomic_resources.test_genomic_scores_impl import (
    _a_str_score_under_a_number_histogram,
)

# ---------------------------------------------------------------------------
# Shared fixtures
# ---------------------------------------------------------------------------

LINEAR_HIST_JSON = json.dumps({
    "bars": [2, 2, 2],
    "bins": [1.0, 1.665, 2.333, 3.0],
    "min_value": 1.0,
    "max_value": 3.0,
    "config": {
        "type": "number",
        "number_of_bins": 3,
        "view_range": {"min": 1.0, "max": 3.0},
        "x_log_scale": False,
        "y_log_scale": False,
    },
})

GRR_CONTENTS: dict = {
    "LinearScore": {
        GR_CONF_FILE_NAME: textwrap.dedent("""
            type: gene_score
            filename: scores.csv
            scores:
            - id: score1
              column_name: score_col
              desc: a numeric score
              small_values_desc: "low is bad"
              large_values_desc: "high is good"
              histogram:
                type: number
                number_of_bins: 3
                x_log_scale: false
                y_log_scale: false
        """),
        "scores.csv": textwrap.dedent("""
            gene,score_col
            G1,1
            G2,2
            G3,1
            G4,2
            G5,3
            G6,3
        """),
        "statistics": {
            "histogram_score1.json": LINEAR_HIST_JSON,
        },
    },
}


@pytest.fixture
def inmemory_repo() -> GenomicResourceRepo:
    return build_inmemory_test_repository(GRR_CONTENTS)


@pytest.fixture
def fs_repo(tmp_path: pathlib.Path) -> GenomicResourceRepo:
    setup_directories(tmp_path, GRR_CONTENTS)
    return build_filesystem_test_repository(tmp_path)


@pytest.fixture
def linear_impl(inmemory_repo: GenomicResourceRepo) -> GeneScoreImplementation:
    res = inmemory_repo.get_resource("LinearScore")
    return GeneScoreImplementation(res)


# ---------------------------------------------------------------------------
# build_gene_score_implementation_from_resource factory
# ---------------------------------------------------------------------------

def test_factory_creates_impl(inmemory_repo: GenomicResourceRepo) -> None:
    res = inmemory_repo.get_resource("LinearScore")
    impl = GeneScoreImplementation(res)
    assert isinstance(impl, GeneScoreImplementation)


def test_factory_raises_on_none() -> None:
    no_resource: Any = None
    with pytest.raises((ValueError, AttributeError)):
        GeneScoreImplementation(no_resource)


# ---------------------------------------------------------------------------
# __init__ wires up gene_score attribute
# ---------------------------------------------------------------------------

def test_init_builds_gene_score(
    inmemory_repo: GenomicResourceRepo,
) -> None:
    res = inmemory_repo.get_resource("LinearScore")
    impl = GeneScoreImplementation(res)
    assert impl.score is not None
    assert impl.score.get_all_scores() == ["score1"]


# ---------------------------------------------------------------------------
# get_template / _get_template_data
# ---------------------------------------------------------------------------

def test_template_loadable_from_environment(
    linear_impl: GeneScoreImplementation,
) -> None:
    from gain.templates import get_jinja_env
    tmpl = get_jinja_env().get_template(linear_impl.template_name)
    assert tmpl is not None


def test_get_template_data_contains_gene_score(
    linear_impl: GeneScoreImplementation,
) -> None:
    data = linear_impl._get_template_data()
    assert "gene_score" in data
    assert data["gene_score"] is linear_impl.score


# ---------------------------------------------------------------------------
# get_info / get_statistics_info
# ---------------------------------------------------------------------------

def test_get_info_returns_html_with_score_id(
    linear_impl: GeneScoreImplementation,
) -> None:
    html = linear_impl.get_info()
    assert isinstance(html, str)
    assert len(html) > 0
    assert "score1" in html


def test_get_info_contains_description(
    linear_impl: GeneScoreImplementation,
) -> None:
    html = linear_impl.get_info()
    assert "a numeric score" in html


def test_get_statistics_info_returns_html(
    linear_impl: GeneScoreImplementation,
) -> None:
    html = linear_impl.get_statistics_info()
    assert isinstance(html, str)
    assert len(html) > 0


# ---------------------------------------------------------------------------
# create_statistics_build_tasks
# ---------------------------------------------------------------------------

def test_create_statistics_build_tasks_count(
    linear_impl: GeneScoreImplementation,
) -> None:
    # 1 score -> 2 tasks: calc + save
    tasks = linear_impl.create_statistics_build_tasks()
    assert len(tasks) == 1
    assert all(isinstance(t, TaskDesc) for t in tasks)


def test_create_statistics_build_tasks_ids_contain_score(
    linear_impl: GeneScoreImplementation,
) -> None:
    tasks = linear_impl.create_statistics_build_tasks()
    task_ids = [t.task.task_id for t in tasks]
    assert any("LinearScore" in tid for tid in task_ids)


def test_create_statistics_build_tasks_skips_null_histogram(
    linear_impl: GeneScoreImplementation,
) -> None:
    # NullHistogramConfig is rejected by GeneScore.__init__, so we must
    # inject it into score_definitions to exercise the skip branch.

    linear_impl.score.score_definitions["null_score"] = GeneScoreDef(
        score_id="null_score",
        column_name="null_score",
        desc="injected null",
        value_type="float",
        hist_conf=NullHistogramConfig(reason="disabled"),
        small_values_desc=None,
        large_values_desc=None,
    )

    histograms = GeneScoreImplementation._build_histograms(
        linear_impl.resource)
    # score1 -> 2 tasks; null_score -> 0 tasks (skipped)
    assert len(histograms) == 1
    assert not any("null_score" in score_id for score_id in histograms)


# ---------------------------------------------------------------------------
# Runtime histogram-build failure: nullify + serialize the reason (#305)
# ---------------------------------------------------------------------------

def _failing_histogram_repo(
    tmp_path: pathlib.Path,
) -> GenomicResourceRepo:
    # A str-typed score with no explicit histogram config falls back to the
    # default categorical config (enforce_type=False). Feeding it >100 distinct
    # integer values raises HistogramError at runtime (add_value's
    # UNIQUE_VALUES_LIMIT guard).
    rows = "".join(f"G{i} {i}\n" for i in range(150))
    return (
        a_grr()
        .with_resource(
            "FailScore",
            a_gene_score()
            .with_score("fail", "str", desc="too many uniques")
            .with_data("gene fail\n" + rows),
        )
        .build_repo(tmp_path)
    )


def test_build_histograms_nullifies_runtime_failure(
    tmp_path: pathlib.Path,
) -> None:
    res = _failing_histogram_repo(tmp_path).get_resource("FailScore")

    histograms = GeneScoreImplementation._build_histograms(res)

    assert isinstance(histograms["fail"], NullHistogram)

    hist_path = tmp_path / "FailScore" / "statistics" / "histogram_fail.json"
    assert hist_path.exists()
    content = json.loads(hist_path.read_text())
    assert content["config"]["type"] == "null"
    assert "unique values" in content["config"]["reason"]


def test_build_histograms_runtime_failure_writes_no_png(
    tmp_path: pathlib.Path,
) -> None:
    res = _failing_histogram_repo(tmp_path).get_resource("FailScore")

    GeneScoreImplementation._build_histograms(res)

    png_path = tmp_path / "FailScore" / "statistics" / "histogram_fail.png"
    assert not png_path.exists()


def test_build_histograms_histogram_error_does_not_escape(
    tmp_path: pathlib.Path,
) -> None:
    # A HistogramError must be caught rather than escape _build_histograms
    # and fail the task-graph task.
    res = _failing_histogram_repo(tmp_path).get_resource("FailScore")

    histograms = GeneScoreImplementation._build_histograms(res)

    assert isinstance(histograms["fail"], NullHistogram)


def test_build_histograms_null_config_writes_no_json(
    tmp_path: pathlib.Path,
) -> None:
    # A null histogram *config* (as opposed to a runtime failure) is still
    # dropped with no JSON written, matching the genomic side. This is distinct
    # from the runtime-failure path, which does serialize a NullHistogram.
    # Since #305 GeneScore.__init__ accepts a NullHistogramConfig, so this is
    # driven by a real resource declaring ``histogram: {type: null}``:
    # _calc_histogram returns None for it and _build_histograms skips it.
    repo = (
        a_grr()
        .with_resource(
            "NullConfigScore",
            a_gene_score()
            .with_score("s")
            .with_histogram({"type": "null", "reason": "disabled"})
            .with_data("gene s\nG1 1\nG2 2\nG3 3\n"),
        )
        .build_repo(tmp_path)
    )
    res = repo.get_resource("NullConfigScore")

    histograms = GeneScoreImplementation._build_histograms(res)

    assert histograms == {}
    json_path = (
        tmp_path / "NullConfigScore" / "statistics" / "histogram_s.json"
    )
    assert not json_path.exists()


def test_build_histograms_null_config_drops_an_earlier_builds_files(
    tmp_path: pathlib.Path,
) -> None:
    a_score = (
        a_gene_score()
        .with_score("s")
        .with_data("gene s\nG1 1\nG2 2\nG3 3\n")
    )
    repo = a_grr().with_resource("Score", a_score).build_repo(tmp_path)
    GeneScoreImplementation._build_histograms(repo.get_resource("Score"))
    statistics = tmp_path / "Score" / "statistics"
    assert (statistics / "histogram_s.png").exists()
    repo = a_grr().with_resource(
        "Score",
        a_score.with_histogram({"type": "null", "reason": "disabled"}),
    ).build_repo(tmp_path)

    GeneScoreImplementation._build_histograms(repo.get_resource("Score"))

    assert not (statistics / "histogram_s.json").exists()
    assert not (statistics / "histogram_s.png").exists()


def test_build_histograms_drops_the_files_of_a_renamed_score(
    tmp_path: pathlib.Path,
) -> None:
    repo = a_grr().with_resource(
        "Score",
        a_gene_score().with_score("old")
        .with_data("gene old\nG1 1\nG2 2\nG3 3\n"),
    ).build_repo(tmp_path)
    GeneScoreImplementation._build_histograms(repo.get_resource("Score"))
    repo = a_grr().with_resource(
        "Score",
        a_gene_score().with_score("new")
        .with_data("gene new\nG1 1\nG2 2\nG3 3\n"),
    ).build_repo(tmp_path)

    GeneScoreImplementation._build_histograms(repo.get_resource("Score"))

    assert sorted(
        path.name
        for path in (tmp_path / "Score" / "statistics").glob("histogram_*")
    ) == ["histogram_new.json", "histogram_new.png"]


def test_create_statistics_build_tasks_multiple_scores() -> None:
    repo = build_inmemory_test_repository({
        "MultiScore": {
            GR_CONF_FILE_NAME: textwrap.dedent("""
                type: gene_score
                filename: scores.csv
                scores:
                - id: alpha
                  desc: first score
                  histogram:
                    type: number
                    number_of_bins: 3
                    x_log_scale: false
                    y_log_scale: false
                - id: beta
                  desc: second score
                  histogram:
                    type: number
                    number_of_bins: 3
                    x_log_scale: false
                    y_log_scale: false
            """),
            "scores.csv": textwrap.dedent("""
                gene,alpha,beta
                G1,1,10
                G2,2,20
                G3,3,30
            """),
            "statistics": {
                "histogram_alpha.json": json.dumps({
                    "bars": [1, 1, 1],
                    "bins": [1.0, 1.665, 2.333, 3.0],
                    "config": {
                        "type": "number",
                        "number_of_bins": 3,
                        "view_range": {"min": 1.0, "max": 3.0},
                        "x_log_scale": False,
                        "y_log_scale": False,
                    },
                }),
                "histogram_beta.json": json.dumps({
                    "bars": [1, 1, 1],
                    "bins": [10.0, 16.65, 23.33, 30.0],
                    "config": {
                        "type": "number",
                        "number_of_bins": 3,
                        "view_range": {"min": 10.0, "max": 30.0},
                        "x_log_scale": False,
                        "y_log_scale": False,
                    },
                }),
            },
        },
    })
    res = repo.get_resource("MultiScore")
    impl = GeneScoreImplementation(res)
    tasks = impl.create_statistics_build_tasks()
    assert len(tasks) == 1


def test_build_histograms_no_spurious_load_errors(
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Building histograms from scratch (no pre-existing statistics files)
    # must not attempt to load not-yet-written histogram files. Such a load
    # logs a spurious "unable to load histogram file" ERROR with a traceback.
    import logging
    setup_directories(tmp_path, {
        "MultiScore": {
            GR_CONF_FILE_NAME: textwrap.dedent("""
                type: gene_score
                filename: scores.csv
                scores:
                - id: alpha
                  desc: first score
                  histogram:
                    type: number
                    number_of_bins: 3
                    x_log_scale: false
                    y_log_scale: false
                - id: beta
                  desc: second score
                  histogram:
                    type: number
                    number_of_bins: 3
                    x_log_scale: false
                    y_log_scale: false
            """),
            "scores.csv": textwrap.dedent("""
                gene,alpha,beta
                G1,1,10
                G2,2,20
                G3,3,30
            """),
        },
    })
    repo = build_filesystem_test_repository(tmp_path)
    res = repo.get_resource("MultiScore")

    with caplog.at_level(
        logging.ERROR, logger="gain.genomic_resources.histogram",
    ):
        GeneScoreImplementation._build_histograms(res)

    assert "unable to load histogram file" not in caplog.text


# _calc_histogram tests (number and categorical)

def test_calc_histogram_number(inmemory_repo: GenomicResourceRepo) -> None:
    res = inmemory_repo.get_resource("LinearScore")
    histogram = GeneScoreImplementation._build_histograms(res)["score1"]
    assert isinstance(histogram, NumberHistogram)
    assert histogram.min_value == 1.0
    assert histogram.max_value == 3.0


def test_calc_histogram_number_over_a_boolean_column(
    tmp_path: pathlib.Path,
) -> None:
    """gain#1338: a True/False column builds a 0/1 histogram, not a null one.

    This is the one route that reaches ``NumberHistogram.add_value`` with a
    numpy scalar: ``_build_histograms`` folds ``GeneScore.get_values()`` --
    literally ``list(df[score_id].values)`` off ``pd.read_csv`` -- straight
    in, with no value-type gate.  A boolean column arrives as ``np.bool_``,
    which is not an ``np.integer``, so the allow-list refused it and
    nullified the score.

    The number histogram is authored here rather than inferred: a ``bool``
    gets a ``NullHistogramConfig`` by default
    (``build_default_histogram_conf``), so declaring one is what puts a
    boolean column in front of ``add_value`` at all.  Once there it folds as
    the 0/1 it holds, the way ``add_batch`` bins a boolean array.
    """
    repo = (
        a_grr()
        .with_resource(
            "genes",
            a_gene_score()
            .with_score("gs_flag", "bool")
            .with_histogram({
                "type": "number",
                "number_of_bins": 2,
                "x_log_scale": False,
                "y_log_scale": False,
            })
            .with_data(textwrap.dedent("""
                gene  gs_flag
                g1    True
                g2    False
                g3    True
            """)),
        )
        .build_repo(tmp_path)
    )
    res = repo.get_resource("genes")

    histogram = GeneScoreImplementation._build_histograms(res)["gs_flag"]

    assert isinstance(histogram, NumberHistogram), \
        getattr(histogram, "reason", histogram)
    assert histogram.bars[0] == 1, "False folds as 0"
    assert histogram.bars[1] == 2, "True folds as 1"


def test_calc_histogram_refuses_an_unknown_histogram_config(
    linear_impl: GeneScoreImplementation,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _UnknownConfig:
        def __str__(self) -> str:
            return "an-unknown-config"

    gene_score = linear_impl.score
    monkeypatch.setattr(
        gene_score, "get_histogram_config",
        lambda _score_id: _UnknownConfig())

    with pytest.raises(
            TypeError, match=r"^Unknown histogram config: an-unknown-config$"):
        GeneScoreImplementation._calc_histogram(gene_score, "score1")


def test_calc_histogram_categorical() -> None:
    repo = build_inmemory_test_repository({
        "CatScore": {
            GR_CONF_FILE_NAME: textwrap.dedent("""
                type: gene_score
                filename: cat.csv
                scores:
                - id: cat
                  desc: categorical
                  histogram:
                    type: categorical
                    value_order: [1, 2, 3]
            """),
            "cat.csv": textwrap.dedent("""
                gene,cat
                G1,1
                G2,2
                G3,3
                G4,1
            """),
            "statistics": {
                "histogram_cat.json": json.dumps({
                    "config": {
                        "type": "categorical",
                        "value_order": [1, 2, 3],
                        "y_log_scale": False,
                        "label_rotation": 0,
                    },
                    "values": {"1": 2, "2": 1, "3": 1},
                }),
            },
        },
    })
    res = repo.get_resource("CatScore")
    histogram = GeneScoreImplementation._build_histograms(res)["cat"]
    assert isinstance(histogram, CategoricalHistogram)
    assert histogram.raw_values[1] == 2
    assert histogram.raw_values[2] == 1
    assert histogram.raw_values[3] == 1


def test_calc_histogram_categorical_int_column_with_missing_values() -> None:
    # #1744: an int-valued categorical column with an empty cell is read by
    # pandas as float64, so the categories arrive as whole-number floats
    # (1.0, 2.0, ...). They must be counted as their int categories, with
    # the missing cell skipped -- not annul the whole histogram.
    repo = build_inmemory_test_repository({
        "genes": {
            GR_CONF_FILE_NAME: textwrap.dedent("""
                type: gene_score
                filename: cat.csv
                scores:
                - id: cat
                  desc: categorical int with missing values
                  histogram:
                    type: categorical
                    value_order: [1, 2, 3]
            """),
            "cat.csv": "gene,cat\nG1,1\nG2,2\nG3,\nG4,3\nG5,2\n",
        },
    })
    res = repo.get_resource("genes")

    histogram = GeneScoreImplementation._build_histograms(res)["cat"]

    assert isinstance(histogram, CategoricalHistogram), \
        getattr(histogram, "reason", histogram)
    assert histogram.raw_values == {1: 1, 2: 2, 3: 1}


def test_calc_histogram_categorical_refuses_non_whole_float() -> None:
    # #1744: only WHOLE-number floats are folded to their int category; a
    # non-whole float is not a category and must not be silently truncated.
    # The histogram is annulled with a reason naming the offending value.
    repo = build_inmemory_test_repository({
        "genes": {
            GR_CONF_FILE_NAME: textwrap.dedent("""
                type: gene_score
                filename: cat.csv
                scores:
                - id: cat
                  desc: categorical with a non-whole float
                  histogram:
                    type: categorical
                    value_order: [1, 2, 3]
            """),
            "cat.csv": "gene,cat\nG1,1\nG2,2.5\nG3,\nG4,3\n",
        },
    })
    res = repo.get_resource("genes")

    histogram = GeneScoreImplementation._build_histograms(res)["cat"]

    assert isinstance(histogram, NullHistogram)
    assert "2.5" in histogram.reason


def test_calc_histogram_categorical_string_values(
    tmp_path: pathlib.Path,
) -> None:
    # #352: a string-valued gene score with a categorical histogram must
    # build a real CategoricalHistogram. Previously the categorical branch
    # coerced every value with int() (after math.isnan()), so a string
    # category raised TypeError and the histogram was silently nullified.
    repo = (
        a_grr()
        .with_resource(
            "genes",
            a_gene_score()
            .with_score("gs_cat", "str")
            .with_histogram(
                {"type": "categorical", "value_order": ["LOW", "HIGH"]},
            )
            .with_data(textwrap.dedent("""
                gene  gs_cat
                g1    LOW
                g2    HIGH
                g3    LOW
            """)),
        )
        .build_repo(tmp_path)
    )
    res = repo.get_resource("genes")

    histogram = GeneScoreImplementation._build_histograms(res)["gs_cat"]

    assert isinstance(histogram, CategoricalHistogram)
    assert histogram.raw_values["LOW"] == 2
    assert histogram.raw_values["HIGH"] == 1


def test_calc_histogram_categorical_string_skips_missing_values() -> None:
    # #352: a missing cell in a string categorical column is read by pandas
    # as a NaN float. It must be skipped (math.isnan is unsafe on strings and
    # a NaN float is rejected by CategoricalHistogram.add_value), leaving the
    # real string categories correctly counted.
    repo = build_inmemory_test_repository({
        "genes": {
            GR_CONF_FILE_NAME: textwrap.dedent("""
                type: gene_score
                filename: cat.csv
                scores:
                - id: gs_cat
                  desc: categorical string
                  histogram:
                    type: categorical
                    value_order: [LOW, HIGH]
            """),
            "cat.csv": "gene,gs_cat\ng1,LOW\ng2,\ng3,HIGH\ng4,LOW\n",
        },
    })
    res = repo.get_resource("genes")

    histogram = GeneScoreImplementation._build_histograms(res)["gs_cat"]

    assert isinstance(histogram, CategoricalHistogram)
    assert histogram.raw_values["LOW"] == 2
    assert histogram.raw_values["HIGH"] == 1
    assert len(histogram.raw_values) == 2  # the NaN row contributes no category


def test_string_categorical_writes_json_and_png(
    tmp_path: pathlib.Path,
) -> None:
    # #352 acceptance: the reproduction from the issue. A string-valued gene
    # score with a categorical histogram must serialize a real categorical
    # histogram_gs_cat.json AND render histogram_gs_cat.png -- previously the
    # json held a serialized NullHistogram and no png was written.
    repo = (
        a_grr()
        .with_resource(
            "genes",
            a_gene_score()
            .with_score("gs_num", "float")
            .with_score("gs_cat", "str")
            .with_histogram(
                {"type": "categorical", "value_order": ["LOW", "HIGH"]},
                score_id="gs_cat",
            )
            .with_data(textwrap.dedent("""
                gene  gs_num  gs_cat
                g1    0.1     LOW
                g2    0.2     HIGH
                g3    0.3     LOW
            """)),
        )
        .build_repo(tmp_path)
    )
    res = repo.get_resource("genes")

    GeneScoreImplementation._build_histograms(res)

    stats = tmp_path / "genes" / "statistics"
    hist_json = json.loads((stats / "histogram_gs_cat.json").read_text())
    assert hist_json["config"]["type"] == "categorical"
    assert (stats / "histogram_gs_cat.png").exists()
    assert (stats / "histogram_gs_cat.png").stat().st_size > 0


# ---------------------------------------------------------------------------
# A number histogram over a non-numeric score is refused at construction
# (gain#1308) -- the construction and repo-repair seams
# ---------------------------------------------------------------------------

_TEXT_GENE_SCORE_RESOURCE_ID = "genes/text"
_A_NUMBER_HISTOGRAM = {"type": "number", "number_of_bins": 4}


def _a_str_gene_score_under_a_number_histogram(
    tmp_path: pathlib.Path,
    histogram: dict | None = None,
) -> GenomicResource:
    """A ``type: str`` gene score whose config asks for a number histogram.

    Text values, so nothing about the column is numeric: the auto-ranging
    min/max pass is what used to die over it (gain#1308).  The gene-score
    twin of ``_a_str_score_under_a_number_histogram`` in the genomic
    score tests, down to the score id, so the two refusals can be laid
    side by side.
    """
    builder = (
        a_gene_score()
        .with_score("MANY", "str")
        .with_histogram(histogram or _A_NUMBER_HISTOGRAM)
        .with_data(textwrap.dedent("""
            gene  MANY
            g1    A
            g2    B
            g3    C
        """))
    )
    return (
        a_grr()
        .with_resource(_TEXT_GENE_SCORE_RESOURCE_ID, builder)
        .build_repo(tmp_path)
        .get_resource(_TEXT_GENE_SCORE_RESOURCE_ID)
    )


@pytest.mark.parametrize(
    "histogram",
    [
        _A_NUMBER_HISTOGRAM,
        {**_A_NUMBER_HISTOGRAM, "view_range": {"min": 0.0, "max": 10.0}},
    ],
    ids=["auto-ranged", "view-range"],
)
def test_a_number_histogram_over_a_str_gene_score_is_refused_at_construction(
    tmp_path: pathlib.Path, histogram: dict,
) -> None:
    """The pairing is a configuration error, named, and raised on load.

    A gene score used to auto-range its number histograms in the
    constructor, and over a text column that died in ``float()`` naming
    neither the resource nor the score (gain#1308).  It is now held to
    ``refuse_unfoldable_histograms`` before that pass, so what it raises
    is the same named error a genomic score raises (gain#1336).

    Over both histogram shapes because ONE rule decides them.  Only the
    auto-ranged shape ever ran the min/max pass and so only it died on
    load; the ``view_range`` one loaded and was nullified later by the
    per-value catch in the statistics build, with the raw histogram
    message.  Refusing both at construction makes what a reader is told
    independent of whether a range happened to be configured.
    """
    res = _a_str_gene_score_under_a_number_histogram(tmp_path, histogram)

    with pytest.raises(MalformedResourceError) as excinfo:
        build_gene_score_from_resource(res)

    message = str(excinfo.value)
    assert _TEXT_GENE_SCORE_RESOURCE_ID in message
    assert "'MANY'" in message
    assert "could not convert string to float" not in message, (
        "the auto-ranging min/max pass ran over the text column; the "
        "refusal has to fire before it, so the anonymous ValueError "
        "never surfaces"
    )


def test_a_gene_score_and_a_genomic_score_refuse_the_pairing_alike(
    tmp_path: pathlib.Path,
) -> None:
    """One rule, so one wording: the families differ only in the address.

    Both families build their definitions on the same ``ScoreDef`` base,
    so the gene score calls the rule the genomic score already had rather
    than restating it; a second copy would drift, a reworded remedy made
    in one place and not the other.  So the two messages have to be the
    same sentence once the ADDRESS -- which resource, which score -- is
    stripped from each.  (That pins the wording; that the accepted types
    are one list is what the two families' ``bool`` tests pin, going red
    together.)  The genomic arm is the gain#1336 fixture itself, so a
    change to that fixture's shape reaches this comparison.
    """
    gene_res = _a_str_gene_score_under_a_number_histogram(tmp_path)
    genomic_res = _a_str_score_under_a_number_histogram(tmp_path)

    with pytest.raises(MalformedResourceError) as gene_excinfo:
        build_gene_score_from_resource(gene_res)
    with pytest.raises(MalformedResourceError) as genomic_excinfo:
        build_score_from_resource(genomic_res)

    def without_address(excinfo: pytest.ExceptionInfo, res_id: str) -> str:
        return str(excinfo.value).replace(res_id, "<resource>")

    gene_message = without_address(gene_excinfo, gene_res.resource_id)
    genomic_message = without_address(
        genomic_excinfo, genomic_res.resource_id)
    assert "score 'MANY'" in gene_message
    assert "a number histogram cannot accumulate" in gene_message
    assert gene_message == genomic_message, (
        "the two families phrase the same refusal differently; the rule "
        "is one function on the shared ScoreDef base, not a copy per family"
    )


def test_repo_repair_names_the_refused_score(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture,
) -> None:
    """What the build log says is the refusal, not the symptom.

    ``repo-repair`` already held a failing gene score to its own resource
    (``test_cli_repair`` pins that), but the line it wrote was the
    symptom, ``could not convert string to float: 'A'``: the resource
    named by the wrapper around it, the score by nothing, the remedy by
    nothing.  The refusal reaching that line, once, with the score and
    the remedy in it, is what an author running the build reads.
    """
    _a_str_gene_score_under_a_number_histogram(tmp_path)

    with caplog.at_level("ERROR"), pytest.raises(SystemExit):
        cli_manage(["repo-repair", "-R", str(tmp_path), "-j", "1"])

    skipped = [
        record.getMessage() for record in caplog.records
        if "skipping statistics for <genes/text>" in record.getMessage()
    ]
    assert len(skipped) == 1, skipped
    assert "score 'MANY'" in skipped[0]
    assert "a number histogram cannot accumulate" in skipped[0]
    assert "could not convert string to float" not in skipped[0], (
        "the build log carries the min/max pass's symptom rather than "
        "the refusal; the author is told what broke, not what to change"
    )


# ---------------------------------------------------------------------------
# _save_histogram (requires writable filesystem repo)
# ---------------------------------------------------------------------------

def test_save_histogram_writes_json_file(
    fs_repo: GenomicResourceRepo,
    tmp_path: pathlib.Path,
) -> None:
    res = fs_repo.get_resource("LinearScore")
    GeneScoreImplementation._build_histograms(res)

    hist_path = (
        tmp_path / "LinearScore" / "statistics" / "histogram_score1.json"
    )
    assert hist_path.exists()
    content = json.loads(hist_path.read_text())
    assert "config" in content
    assert "bars" in content


def test_save_histogram_writes_png_image(
    fs_repo: GenomicResourceRepo,
    tmp_path: pathlib.Path,
) -> None:
    res = fs_repo.get_resource("LinearScore")
    GeneScoreImplementation._build_histograms(res)

    png_path = tmp_path / "LinearScore" / "statistics" / "histogram_score1.png"
    assert png_path.exists()
    assert png_path.stat().st_size > 0


# ---------------------------------------------------------------------------
# calc_statistics_hash
# ---------------------------------------------------------------------------

def test_calc_statistics_hash_is_json(
    linear_impl: GeneScoreImplementation,
) -> None:
    result = linear_impl.calc_statistics_hash()
    assert isinstance(result, bytes)
    parsed = json.loads(result.decode())
    assert "score_config" in parsed
    assert "score_file" in parsed


def test_calc_statistics_hash_score_config_contains_score_id(
    linear_impl: GeneScoreImplementation,
) -> None:
    parsed = json.loads(linear_impl.calc_statistics_hash().decode())
    ids = [entry["id"] for entry in parsed["score_config"]]
    assert "score1" in ids


def test_calc_statistics_hash_changes_when_data_changes() -> None:
    def make_repo(val: str) -> GenomicResourceRepo:
        return build_inmemory_test_repository({
            "S": {
                GR_CONF_FILE_NAME: textwrap.dedent("""
                    type: gene_score
                    filename: s.csv
                    scores:
                    - id: s
                      desc: score
                      histogram:
                        type: number
                        number_of_bins: 3
                        x_log_scale: false
                        y_log_scale: false
                """),
                "s.csv": f"gene,s\nG1,{val}\nG2,2\n",
                "statistics": {
                    "histogram_s.json": json.dumps({
                        "bars": [1, 1],
                        "bins": [1.0, 1.5, 2.0],
                        "config": {
                            "type": "number",
                            "number_of_bins": 2,
                            "view_range": {"min": 1.0, "max": 2.0},
                            "x_log_scale": False,
                            "y_log_scale": False,
                        },
                    }),
                },
            },
        })

    impl1 = GeneScoreImplementation(make_repo("1").get_resource("S"))
    impl2 = GeneScoreImplementation(make_repo("99").get_resource("S"))
    assert impl1.calc_statistics_hash() != impl2.calc_statistics_hash()


def test_calc_statistics_hash_carries_correctly_rounded_data_min(
    tmp_path: pathlib.Path,
) -> None:
    # A score with no view_range takes its range from the data, so the
    # hash carries the parsed minimum; a pandas parser that is not
    # correctly rounded reads this literal one ULP off (gain#2201).
    literal = "0.005897617362585515"
    res = (
        a_gene_score()
        .with_score("s")
        .with_data(f"""
            gene s
            G1   {literal}
            G2   100.0
        """)
        .build_resource(tmp_path)
    )

    parsed = json.loads(
        GeneScoreImplementation(res).calc_statistics_hash().decode())

    view_range = parsed["score_config"][0]["hist_conf"]["view_range"]
    assert view_range["min"] == float(literal)


def test_calc_statistics_hash_deterministic(
    inmemory_repo: GenomicResourceRepo,
) -> None:
    res = inmemory_repo.get_resource("LinearScore")
    impl = GeneScoreImplementation(res)
    assert impl.calc_statistics_hash() == impl.calc_statistics_hash()


# ---------------------------------------------------------------------------
# calc_info_hash
# ---------------------------------------------------------------------------

def test_calc_info_hash(linear_impl: GeneScoreImplementation) -> None:
    assert linear_impl.calc_info_hash() == b"placeholder"


def test_collect_index_info_header_includes_score_fields(
    linear_impl: GeneScoreImplementation,
) -> None:
    header, _ = linear_impl.collect_index_info()
    assert "score_ids" in header
    assert "score_descriptions" in header


def test_collect_index_info_header_includes_base_fields(
    linear_impl: GeneScoreImplementation,
) -> None:
    header, _ = linear_impl.collect_index_info()
    for field in ("full_id", "id", "type"):
        assert field in header


def test_collect_index_info_score_ids_contains_score_id(
    linear_impl: GeneScoreImplementation,
) -> None:
    header, row = linear_impl.collect_index_info()
    score_ids_value = row[header.index("score_ids")]
    assert "score1" in score_ids_value


def test_collect_index_info_score_descriptions_contains_desc(
    linear_impl: GeneScoreImplementation,
) -> None:
    header, row = linear_impl.collect_index_info()
    score_descriptions_value = row[header.index("score_descriptions")]
    assert "a numeric score" in score_descriptions_value


def test_collect_index_info_multiple_scores_space_joined() -> None:
    repo = build_inmemory_test_repository({
        "MultiScore": {
            GR_CONF_FILE_NAME: textwrap.dedent("""
                type: gene_score
                filename: scores.csv
                scores:
                - id: alpha
                  desc: first score
                  histogram:
                    type: number
                    number_of_bins: 3
                    x_log_scale: false
                    y_log_scale: false
                - id: beta
                  desc: second score
                  histogram:
                    type: number
                    number_of_bins: 3
                    x_log_scale: false
                    y_log_scale: false
            """),
            "scores.csv": textwrap.dedent("""
                gene,alpha,beta
                G1,1,10
                G2,2,20
            """),
        },
    })
    impl = GeneScoreImplementation(repo.get_resource("MultiScore"))
    header, row = impl.collect_index_info()
    score_ids_value = row[header.index("score_ids")]
    assert "alpha" in score_ids_value
    assert "beta" in score_ids_value
    score_descriptions_value = row[header.index("score_descriptions")]
    assert "first score" in score_descriptions_value
    assert "second score" in score_descriptions_value


def test_collect_index_info_row_length_matches_header(
    linear_impl: GeneScoreImplementation,
) -> None:
    header, row = linear_impl.collect_index_info()
    assert len(header) == len(row)


def test_collect_index_info_identical_to_genomic_impl() -> None:
    # #307 acceptance criterion: the gene and genomic collect_index_info
    # implementations must be textually identical so #309 can lift the
    # method to a shared base verbatim.
    import inspect

    from gain.genomic_resources.implementations.genomic_scores_impl import (
        GenomicScoreImplementation,
    )

    gene_src = inspect.getsource(GeneScoreImplementation.collect_index_info)
    genomic_src = inspect.getsource(
        GenomicScoreImplementation.collect_index_info,
    )
    assert textwrap.dedent(gene_src) == textwrap.dedent(genomic_src)
