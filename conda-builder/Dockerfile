# CI image used by the tag-driven release pipeline to build conda
# packages (rattler-build) and Python wheels/sdists (`uv build`)
# for every sub-project, plus push them to Anaconda.org
# (anaconda-client). `git` is also installed because hatch-vcs
# derives the embedded PEP 440 version from the git tree.
#
# Usage:
#   docker build -f conda-builder/Dockerfile -t gain-conda-builder-ci .
#   docker run --rm \
#       -v $PWD:/workspace \
#       -w /workspace \
#       gain-conda-builder-ci \
#       rattler-build build --recipe core/conda-recipe/recipe.yaml \
#           --output-dir conda/core

# syntax=docker/dockerfile:1.7
FROM mambaorg/micromamba:2.3.2

USER root
RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates \
        git \
    && rm -rf /var/lib/apt/lists/*

USER mambauser
# anaconda-client provides `anaconda upload`, used by the
# tag-driven release pipeline to publish .conda packages to the
# iossifovlab org on Anaconda.org. uv builds the wheels/sdists
# in the same pipeline. rattler-index turns a gain-core .conda
# copied from an upstream build into a local channel for the
# annotator integration jobs (conda-builder/annotator_package.sh).
# Same image, no PATH change (/opt/conda/bin is already on PATH
# below). conda-lock writes the committed conda-lock.yml, and the
# root Jenkinsfile checks with it that the lock matches its env files
# (gain#2391). Its version is pinned, so the check and a developer
# refresh write the same lock format.
RUN micromamba install -n base -y -c conda-forge \
        rattler-build rattler-index anaconda-client uv \
        conda-lock==4.1.0 \
    && micromamba clean --all --yes

# Make the rattler-build binary callable directly without `micromamba run`.
ENV PATH="/opt/conda/bin:$PATH"

WORKDIR /workspace
