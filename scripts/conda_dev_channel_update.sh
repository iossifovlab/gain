#!/usr/bin/env bash
# Prune and index the dev conda channel on the wheel host.
#
# Usage: conda_dev_channel_update.sh <channel-dir> [<index-command>]
#
# conda_dev_channel_publish.sh sends this script to the host on the
# stdin of ssh, so the host keeps no copy.
set -euo pipefail

channel=${1:?usage: conda_dev_channel_update.sh <channel-dir> [<index-command>]}
max_age_days=30

# Delete each .conda file in noarch/ that is older than max_age_days,
# but keep the newest file of each package name, whatever its age. The
# package name is the file name without its last two `-` fields:
# gain-demo-annotator-2026.12.1-py_0.conda is gain-demo-annotator.
prune() {
    local cutoff
    cutoff=$(( $(date +%s) - max_age_days * 24 * 60 * 60 ))
    find "$noarch" -maxdepth 1 -type f -name '*.conda' -printf '%T@ %f\n' \
        | sort -rn \
        | awk -v cutoff="$cutoff" '{
            name = $2
            sub(/-[^-]*-[^-]*\.conda$/, "", name)
            if (name in seen && $1 < cutoff) print $2
            seen[name] = 1
        }' \
        | while read -r file; do
            rm -f -- "${noarch:?}/${file:?}"
        done
}

# Index the channel with rattler-index in a throwaway public container:
# the wheel host has docker and no conda tooling. The stock micromamba
# image has no rattler-index, so the command installs it first. The tag
# is the one of conda-builder/Dockerfile. The container runs as the ssh
# user, so the index files belong to that user. The rattler-index version
# is pinned, so a new conda-forge release does not run on the host
# unreviewed. --force rebuilds repodata.json from every file: a rebuild of
# one commit overwrites a .conda file under the same name, and an
# incremental run would keep the old checksum of that file. The empty
# --entrypoint skips the entrypoint of the image: it activates the base
# environment at MAMBA_ROOT_PREFIX, and /tmp/mamba does not exist yet.
default_index() {
    docker run --rm \
        --entrypoint "" \
        --user "$(id -u):$(id -g)" \
        -e HOME=/tmp \
        -e MAMBA_ROOT_PREFIX=/tmp/mamba \
        -v "$1":/work \
        mambaorg/micromamba:2.3.2 \
        sh -c 'micromamba create -y -p /tmp/ri -c conda-forge \
                "rattler-index==0.34.12" \
            && /tmp/ri/bin/rattler-index fs --force /work'
}

mkdir -p "$channel/noarch"
channel=$(cd "$channel" && pwd -P)
noarch="$channel/noarch"

# Two publishes can run at one time: one from gain and one from gpf.
exec 9>"$channel/.lock"
flock 9

prune
if [ $# -ge 2 ]; then
    # The tests replace the index command. The command gets the channel
    # directory as $1.
    bash -c "$2" index "$channel"
else
    default_index "$channel"
fi
