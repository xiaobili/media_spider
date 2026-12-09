#!/bin/sh
set -e

DATA_DIR="${MEDIASPIDER_DATA_DIR:-/data}"
mkdir -p "$DATA_DIR"
chown -R app:app "$DATA_DIR"

# Media mounts are usually owned by the host user; writing media requires the
# host to grant the container user access. Do not recursively chown /media.
exec gosu app "$@"
