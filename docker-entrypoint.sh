#!/bin/sh
set -eu
if [ "${1:-}" = "serve-hosted" ]; then
    if [ "${D2DV_EPHEMERAL_STORAGE:-false}" != "true" ] && ! mountpoint -q /var/data; then
        echo 'Mount a persistent disk at /var/data for hosted batches.' >&2
        exit 1
    fi
    install -d -m 0700 -o validator -g validator /var/data/batches
fi
exec gosu validator d2dv "$@"
