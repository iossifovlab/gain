# CI image for `gain-core`.
#
# Build from the repo root so the workspace manifests and uv.lock are in the
# build context:
#     docker build -f core/Dockerfile -t gain-core-ci .
#
# Default CMD runs the test suite. Override for linters:
#     docker run --rm gain-core-ci ruff check core/
#     docker run --rm gain-core-ci mypy gain

# syntax=docker/dockerfile:1.7
ARG PYTHON_IMAGE=python:3.13-slim
FROM ${PYTHON_IMAGE}

COPY --from=ghcr.io/astral-sh/uv:0.11.3 /uv /uvx /usr/local/bin/

# System deps for building wheels that have no prebuilt binaries for the
# interpreter this image is built on (notably pyBigWig: needs gcc + libcurl).
#
# libhdf5-dev + pkg-config are for h5py, which `gain-core` pulls in through
# `anndata`. h5py ships no cp314 wheel before 3.15.0, and `uv.lock` cannot
# move past 3.14.0 while `spliceai_annotator` holds tensorflow 2.21.0, which
# requires `h5py>=3.11.0,<3.15.0` -- one lock resolves the whole workspace,
# so the cap binds `gain-core` too. On python:3.14-slim uv therefore builds
# h5py from its sdist, and that needs the HDF5 headers. The 3.12 and 3.13
# images resolve to a wheel and never compile it. #299 made tensorflow an
# optional extra, but the lock still resolves it, so the cap still binds.
# Droppable once tensorflow leaves the lock and it can go to h5py>=3.15.
RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential \
        libcurl4-openssl-dev \
        libhdf5-dev \
        pkg-config \
        git \
    && rm -rf /var/lib/apt/lists/*

# Wait out a slow package index: the uv defaults (30 s HTTP read, 300 s
# cache lock) failed 5 of 12 cells of gain-python-matrix #240.
ENV UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    UV_PYTHON_DOWNLOADS=never \
    UV_HTTP_TIMEOUT=120 \
    UV_LOCK_TIMEOUT=900 \
    PYTHONHASHSEED=0

# crapper computes the CRAP table that the core stage of the root
# Jenkinsfile archives (#2061). mutator writes the mutation report of
# the nightly gain-mutator job (#2062). They are CI tools, not
# dependencies of any member: neither is on conda-forge, and a pyproject
# entry would flow into the files that scripts/conda_env.py renders.
# `uv tool install` puts both in one tool environment, `mutator`, which
# no `uv sync` below touches (each sync removes every package that
# uv.lock does not list). mutator imports crapper from that environment
# for its namespace and function names, so the image holds one crapper.
# `--with-executables-from` also puts the `crapper` command on PATH.
# The constraints file is the only workspace input before the layer, so
# a change of the workspace sources keeps the layer cached.
# core/ci-tool-constraints.txt pins the tree-sitter packages exactly.
# To refresh the pins:
# 1. Use the same Python as the image. Install both tools at the
#    revisions below in a separate tool environment: set UV_TOOL_DIR and
#    UV_TOOL_BIN_DIR to new directories.
# 2. Omit --constraints and pass --with 'tree-sitter-language-pack<2'.
#    The pinned crapper imports `download` and `get_parser`, and version
#    2.0.0 of the pack has neither (iossifovlab/gpf#1579).
# 3. Run the Python grammar download below with the Python of that
#    tool environment.
# 4. Run the crapper of that tool environment on a Python file. Check
#    that its output has function rows.
# 5. Record the resolved versions of both packages in the constraints
#    file.
# 6. Check the new pins on each Python version of
#    Jenkinsfile.python-matrix.
# crapper downloads its tree-sitter grammar on first use, so the build
# fetches the Python grammar here and the CI run needs no download. The
# grammar lives in the tool environment, so its Python fetches it.
# CRAPPER_REV pins crapper, and MUTATOR_REV pins mutator. Two files
# hold these pins: this file and core/Dockerfile.conda, the image of the
# core stage. Change both files together.
# core/tests/test_ci_tool_pins.py fails when the two files disagree.
# The `command -v` checks fail this RUN when the install puts no
# `mutator` or no `crapper` on PATH.
# A failed install or grammar fetch fails this RUN on purpose. Docker
# caches no failed layer, so the next build retries the install. A
# fallback such as `|| echo` would cache a layer without crapper, and
# every later build on that agent would archive an empty CRAP table.
# At run time, the core stage fails the build only on a CRAP score
# above 10.0 in a changed file (scripts/crap_gate.sh, #2123). A crapper
# tool fault there passes. An uncached failed install, in contrast,
# fails the image build. That build failure
# reaches every build of this Dockerfile: the "core (duckdb 1.5)" stage,
# the "Core wheel (docs-only)" stage and the "Build docs" stage of the
# root Jenkinsfile, Jenkinsfile.python-matrix and
# core/Jenkinsfile.integration. The core stage builds
# core/Dockerfile.conda, which has its own copy of this install, so a
# failed install there fails the core stage.
# A docs-only build then has no core wheel for gpf to fetch. The image
# build fails on purpose: the same build already needs the network for
# apt and PyPI, so a failed install is not a new kind of fault.
ARG CRAPPER_REV=6fd92c4c9bcc56efb64a2f8743d5a2993bcfd42d
ARG MUTATOR_REV=a5a0cb803b66e0cdb8bf471b3b08af701d424a41
ENV UV_TOOL_DIR=/opt/uv-tools \
    UV_TOOL_BIN_DIR=/usr/local/bin
COPY core/ci-tool-constraints.txt /opt/ci-tool-constraints.txt
RUN --mount=type=cache,target=/root/.cache/uv \
    uv tool install "mutator @ git+https://github.com/unclebob/mutator@${MUTATOR_REV}" \
        --with-executables-from "crapper @ git+https://github.com/unclebob/crapper@${CRAPPER_REV}" \
        --constraints /opt/ci-tool-constraints.txt \
    && command -v mutator && command -v crapper \
    && /opt/uv-tools/mutator/bin/python -c \
        "from tree_sitter_language_pack import download; download(['python'])"

WORKDIR /workspace

# Workspace manifests first — maximises layer cache hits when only source changes.
COPY pyproject.toml uv.lock ruff.toml mypy.ini pylintrc ./
# The sdist of each member copies the repository LICENSE from one level
# up (`force-include` of `../LICENSE`), so `uv build` needs it here.
COPY LICENSE ./
COPY core/pyproject.toml ./core/
COPY demo_annotator/pyproject.toml ./demo_annotator/
COPY vep_annotator/pyproject.toml ./vep_annotator/
COPY spliceai_annotator/pyproject.toml ./spliceai_annotator/

RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --package gain-core --group dev --frozen --no-install-project

# The mini-GRR fixture submodule (gain#991), which
# `tests/small/genomic_resources/info_pages` builds and validates. It lives
# at the repository root rather than under `core/`; that means `core/` alone
# is no longer the whole test context, and this line is what the suite's
# guard reports as missing when it is absent. Copied before `core/` because
# the pinned fixture changes far less often than the source does.
#
# The root location was chosen so a GRR Playwright project could copy the
# same path. That project arrived as `info_pages_e2e` (gain#987) and does
# not use it: its assertions need a contig whose genome cannot measure it,
# which mini-GRR should not carry, so it generates its own fixture from
# `gain.genomic_resources.testing.info_page_fixtures`. The root location is
# now simply where the submodule is pinned.
COPY test_fixtures/ ./test_fixtures/

COPY core/ ./core/
# tests/small/test_docs_autosummary_outline.py reads the Gene Models page
# source to compare its autosummary outline with the classes (#1895). The
# test fails, not skips, when the page is absent.
COPY docs/source/development/resources/ ./docs/source/development/resources/
# tests/small/task_graph/test_running_in_parallel_page.py reads the
# options that the "Running in parallel" page names and fails when the
# page is absent.
COPY docs/source/running_in_parallel.rst ./docs/source/
# tests/small/genomic_resources/test_grr_page_liftover_chains.py reads the
# liftover chain examples of the GRR page and fails, not skips, when the
# page is absent.
COPY docs/source/grr.rst ./docs/source/
# tests/small/test_docs_autosummary_outline.py reads the Graphs page of
# the task graph chapter and fails, not skips, when the page is absent.
COPY docs/source/development/task_graph/ ./docs/source/development/task_graph/
# tests/small/test_docs_autosummary_outline.py reads the binning pages
# and fails, not skips, when a page is absent.
COPY docs/source/development/binning/ ./docs/source/development/binning/
# tests/small/annotation/test_docs_testing_an_annotator.py reads the
# "Writing an annotator" page and fails, not skips, when it is absent.
COPY docs/source/development/annotators/ ./docs/source/development/annotators/
# tests/small/test_coverage_badge.py reads docs/build_docs.sh to check
# where the badge call sits, and fails, not skips, when it is absent.
COPY docs/build_docs.sh ./docs/
# The repo-root scripts/ belongs to no project; the core CI stage lints
# it (#1327), so this image is the one that has to carry it.
COPY scripts/ ./scripts/

RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --package gain-core --group dev --frozen

# Extra gain-core dependency groups, as uv flags -- e.g.
# `--build-arg UV_SYNC_FLAGS="--group scanpy-drift"`. Empty by default, so
# the main CI image is unchanged: scanpy pulls in numba, llvmlite,
# scikit-learn and statsmodels, and gain no longer uses it for anything
# (ADR 0014). Only the integration image asks for it, to run the tests
# that hold gain's own 10x readers against the ones they replaced.
#
# `--directory core` because the group is declared on the gain-core
# member, and `--group` resolves against the project uv is pointed at
# rather than against `--package`: run from the workspace root it fails
# with "Group `scanpy-drift` is not defined in the project's
# dependency-groups".
ARG UV_SYNC_FLAGS=""
RUN --mount=type=cache,target=/root/.cache/uv \
    if [ -n "${UV_SYNC_FLAGS}" ]; then \
        uv sync --directory core --package gain-core --group dev --frozen \
            ${UV_SYNC_FLAGS}; \
    fi

# tests/test_conda_deps.py renders environment.yml, dev-environment.yml and
# spliceai-environment.yml from the workspace pyprojects with
# scripts/conda_env.py and compares them with the committed files (#1639,
# #1640, #1643), and holds each rattler-build recipe's run list to its
# pyproject (#1641; the core recipe arrives with core/). It also holds the
# pytest pin of core/conda-integration/run.sh (copied with core/) to the
# uv.lock copied above (#2057). Copied after both syncs: none of these
# files is an input to them.
COPY environment.yml dev-environment.yml ./
COPY spliceai_annotator/spliceai-environment.yml ./spliceai_annotator/
COPY web_api/pyproject.toml ./web_api/
COPY demo_annotator/conda-recipe/recipe.yaml ./demo_annotator/conda-recipe/
COPY vep_annotator/conda-recipe/recipe.yaml ./vep_annotator/conda-recipe/
COPY spliceai_annotator/conda-recipe/recipe.yaml ./spliceai_annotator/conda-recipe/
# tests/small/test_claude_md_size.py reads CLAUDE.md and the files of
# docs/agents/ that it points to, and fails, not skips, when they are
# absent (#2745). Copied after both syncs: neither is an input to them.
COPY CLAUDE.md ./
COPY docs/agents/ ./docs/agents/

ENV PATH="/workspace/.venv/bin:$PATH"
WORKDIR /workspace/core

CMD ["pytest", "-v", "-n", "auto", "tests/"]
