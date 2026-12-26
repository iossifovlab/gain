# CI image for the gain-conda-integration job (#1429): installs the
# gain-core .conda the root build archived, the way a user would, and
# runs core/tests -- the small tier, then tests/integration -- against
# the INSTALLED package (#1514).
#
# Same micromamba base as conda-builder/ (which builds the .conda this
# image consumes). The image carries only tooling plus a copy of the
# test suite; the package under test, the node-local grr_seqpipe tree
# and the reports directory are bind-mounted at run time, so the image
# build is cheap and cacheable and the solve happens fresh every run.
#
# Usage (from the repo root; see core/Jenkinsfile.conda-integration):
#   docker build -f core/conda-integration/Dockerfile -t gain-conda-integration-ci .
#   mkdir -p "$HOME/conda_pkgs_cache"
#   docker run --rm --user "$(id -u):$(id -g)" \
#       -e HOME=/tmp -e MAMBA_ROOT_PREFIX=/tmp/mamba \
#       -v "$HOME/conda_pkgs_cache:/tmp/mamba/pkgs" \
#       -v "$PWD/dist/conda:/dist/conda:ro" \
#       -v /data/grr/grr_seqpipe:/grr/grr_seqpipe:ro \
#       -v "$PWD/reports/conda-integration:/reports" \
#       -e GRR_INTEGRATION_DIR=/grr/grr_seqpipe \
#       gain-conda-integration-ci
#
# The small tier runs with the http/s3 schemes enabled, so the job also
# joins the container to the apache + s3 compose network, passes
# HTTP_HOST / S3_HOST, and binds the directory apache serves at
# /testbed/core/tests/.test_grr with HTTP_GRR_DIR naming it (#1571).
# Without those the http/s3 cases fail on connection, not skip.
#
# The container is run as the Jenkins user (not the image's mambauser)
# so the reports it writes are owned by the agent on the host, the same
# reason the root Jenkinsfile's `Conda packages` stage does it. That is
# why the env is created under /tmp (MAMBA_ROOT_PREFIX) rather than in
# /opt/conda, which an arbitrary UID cannot write to.
#
# The cache mount is optional -- without it micromamba downloads into
# the container and throws it away -- but the job always passes it: it
# is the agent's shared package cache (#1602), whose rules run.sh's
# header sets out. run.sh relies on flock(1), which util-linux puts in
# the base image.

# syntax=docker/dockerfile:1.7
FROM mambaorg/micromamba:2.3.2

USER root
RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates \
    && rm -rf /var/lib/apt/lists/*

USER mambauser
# rattler-index turns the flat directory of copied .conda files into a
# real channel (noarch/repodata.json) that `-c file://...` can solve
# from. Lighter than conda-index, which drags the whole `conda` python
# package into the base env (what gpf's docs_e2e image does).
RUN micromamba install -n base -y -c conda-forge rattler-index \
    && micromamba clean --all --yes

ENV PATH="/opt/conda/bin:$PATH"

# The test bed mirrors the repo's shape -- core/tests, core/pytest.ini,
# core/pyproject.toml and test_fixtures/mini-GRR under one root -- and
# NOTHING else from the source tree, so core/gain/ can never end up on
# sys.path and shadow the installed package. run.sh asserts that before
# pytest starts. The shape matters: the info-page suite finds the
# mini-GRR fixture by walking up from its conftest to the root shared
# with test_fixtures/, and a few tests read core/pyproject.toml to check
# the entry points the installed package declares against the source's
# (#1514). Both are data, not code.
#
# The tests write under the working directory (task-graph logs, scratch
# work dirs, the pytest cache) and the container runs as the agent's
# UID, not the image's user, so the bed is made writable by anyone.
COPY --chown=mambauser:mambauser core/tests /testbed/core/tests
COPY --chown=mambauser:mambauser core/pytest.ini core/pyproject.toml \
    /testbed/core/
COPY --chown=mambauser:mambauser test_fixtures/mini-GRR \
    /testbed/test_fixtures/mini-GRR
# tests/small/test_docs_autosummary_outline.py reads the Gene Models page
# source and fails, not skips, when the page is absent (#1895).
COPY --chown=mambauser:mambauser docs/source/development/resources \
    /testbed/docs/source/development/resources
# tests/small/task_graph/test_running_in_parallel_page.py reads the
# options that the "Running in parallel" page names and fails when the
# page is absent.
COPY --chown=mambauser:mambauser docs/source/running_in_parallel.rst \
    /testbed/docs/source/
# tests/small/genomic_resources/test_grr_page_liftover_chains.py reads the
# liftover chain examples of the GRR page and fails, not skips, when the
# page is absent.
COPY --chown=mambauser:mambauser docs/source/grr.rst \
    /testbed/docs/source/
# tests/small/test_docs_autosummary_outline.py reads the Graphs page of
# the task graph chapter and fails, not skips, when the page is absent.
COPY --chown=mambauser:mambauser docs/source/development/task_graph \
    /testbed/docs/source/development/task_graph
# tests/small/test_docs_autosummary_outline.py reads the binning pages
# (test_binning_pages_document_each_exported_name_once) and fails, not
# skips, when a page is absent.
COPY --chown=mambauser:mambauser docs/source/development/binning \
    /testbed/docs/source/development/binning
# tests/small/annotation/test_docs_testing_an_annotator.py reads the
# "Writing an annotator" page and fails, not skips, when it is absent.
COPY --chown=mambauser:mambauser docs/source/development/annotators \
    /testbed/docs/source/development/annotators
# tests/small/test_pypi_probe.py runs scripts/pypi_probe.sh and fails,
# not skips, when the script is absent (#1960).
COPY --chown=mambauser:mambauser scripts/pypi_probe.sh /testbed/scripts/
# tests/small/test_anaconda_token_probe.py runs
# scripts/anaconda_token_probe.sh and fails, not skips, when the script
# is absent (#2533).
COPY --chown=mambauser:mambauser scripts/anaconda_token_probe.sh \
    /testbed/scripts/
# tests/small/test_github_token_probe.py runs
# scripts/github_token_probe.sh and fails, not skips, when the script
# is absent (#2367).
COPY --chown=mambauser:mambauser scripts/github_token_probe.sh \
    /testbed/scripts/
# tests/small/test_crap_report_html.py and tests/small/test_crap_churn.py
# load scripts/crap_report_html.py and fail, not skip, when the script
# is absent (#2061, #2250).
COPY --chown=mambauser:mambauser scripts/crap_report_html.py \
    /testbed/scripts/
# tests/small/test_crap_gate.py runs scripts/crap_gate.sh and fails,
# not skips, when the script is absent (#2123).
COPY --chown=mambauser:mambauser scripts/crap_gate.sh /testbed/scripts/
# tests/small/test_mutator_nightly.py runs scripts/mutator_nightly.sh
# and fails, not skips, when the script is absent (#2062).
COPY --chown=mambauser:mambauser scripts/mutator_nightly.sh \
    /testbed/scripts/
# tests/small/test_bioconda_lag_check.py loads scripts/bioconda_lag_check.py
# and fails, not skips, when the script is absent (#1968).
COPY --chown=mambauser:mambauser scripts/bioconda_lag_check.py \
    /testbed/scripts/
# tests/small/test_bombadil_summary.py loads scripts/bombadil_summary.py,
# reads scripts/bombadil_known_errors.txt, and fails, not skips, when
# either file is absent (#2689, #2690).
COPY --chown=mambauser:mambauser scripts/bombadil_summary.py \
    scripts/bombadil_known_errors.txt /testbed/scripts/
# tests/small/test_bombadil_explore.py runs scripts/bombadil_explore.sh
# and fails, not skips, when the script is absent (#2699).
COPY --chown=mambauser:mambauser scripts/bombadil_explore.sh \
    /testbed/scripts/
# tests/small/test_release_notes.py loads scripts/release_notes.py and
# fails, not skips, when the script is absent (#2364).
COPY --chown=mambauser:mambauser scripts/release_notes.py \
    /testbed/scripts/
# tests/small/test_coverage_badge.py loads scripts/coverage_badge.py and
# reads docs/build_docs.sh, and fails, not skips, when either file is
# absent (#2314).
COPY --chown=mambauser:mambauser scripts/coverage_badge.py \
    /testbed/scripts/
COPY --chown=mambauser:mambauser docs/build_docs.sh /testbed/docs/
# tests/small/test_check_pure_move.py runs scripts/check_pure_move.py and
# fails, not skips, when the script is absent (#2266).
COPY --chown=mambauser:mambauser scripts/check_pure_move.py \
    /testbed/scripts/
# tests/small/test_conda_dev_channel.py runs
# scripts/conda_dev_channel_update.sh and scripts/conda_dev_channel_publish.sh
# and fails, not skips, when a script is absent (#2602).
COPY --chown=mambauser:mambauser scripts/conda_dev_channel_update.sh \
    scripts/conda_dev_channel_publish.sh /testbed/scripts/
# tests/small/test_claude_md_size.py reads CLAUDE.md and the files of
# docs/agents/ that it points to, and fails, not skips, when they are
# absent (#2745).
COPY --chown=mambauser:mambauser CLAUDE.md /testbed/
COPY --chown=mambauser:mambauser docs/agents /testbed/docs/agents
RUN chmod -R a+rwX /testbed
# duckdb_avx2.sh pins DuckDB 1.x on a CPU without AVX2 (#2738); run.sh
# calls it before and after the solve.
COPY --chown=mambauser:mambauser core/conda-integration/run.sh \
    core/conda-integration/assert_installed.py \
    core/conda-integration/duckdb_avx2.sh /opt/conda-integration/

WORKDIR /testbed/core
ENTRYPOINT ["/bin/bash", "/opt/conda-integration/run.sh"]
