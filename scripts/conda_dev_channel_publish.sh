#!/usr/bin/env bash
# Publish .conda files to the dev conda channel on wheels.seqpipe.org.
#
# Usage: conda_dev_channel_publish.sh <file.conda>...
#
# The root Jenkinsfile runs the script on the agent, inside sshagent with
# the wheels-seqpipe-ssh-key credential. The script copies the files with
# rsync, then runs conda_dev_channel_update.sh on the host. ssh sends the
# update script on stdin, so the host keeps no copy.
set -euo pipefail

if [ $# -lt 1 ]; then
    echo "usage: conda_dev_channel_publish.sh <file.conda>..." >&2
    exit 2
fi

here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
host=seqpipe@wheels.seqpipe.org
channel=/data/wheels/conda-dev
ssh_opts=(-o BatchMode=yes -o StrictHostKeyChecking=accept-new)

# --rsync-path creates noarch/ on the first publish. --chmod makes the
# files readable by nginx: rattler-build writes them with mode 0600.
rsync -v --times --chmod=D755,F644 \
    -e "ssh ${ssh_opts[*]}" \
    --rsync-path="mkdir -p $channel/noarch && rsync" \
    "$@" \
    "$host:$channel/noarch/"

ssh "${ssh_opts[@]}" "$host" bash -s -- "$channel" \
    < "$here/conda_dev_channel_update.sh"
