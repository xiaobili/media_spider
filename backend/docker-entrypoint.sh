#!/bin/sh
set -e

DATA_DIR="${MEDIASPIDER_DATA_DIR:-/data}"
PUID="${PUID:-1000}"
PGID="${PGID:-1000}"

case "${PUID}${PGID}" in
    *[!0-9]*)
        echo "PUID and PGID must be numeric (got PUID=${PUID} PGID=${PGID})" >&2
        exit 1
        ;;
esac

if [ "$(id -u)" = "0" ]; then
    # Match the container user to the host owner of the mounted media so
    # renames and writes inside /media do not fail with EACCES. The fixed uid
    # baked into the image rarely equals the host user's uid.
    if [ "$(id -g app)" != "$PGID" ]; then
        groupmod -o -g "$PGID" app
    fi
    if [ "$(id -u app)" != "$PUID" ] || [ "$(id -g app)" != "$PGID" ]; then
        usermod -o -u "$PUID" -g "$PGID" app
    fi

    mkdir -p "$DATA_DIR"
    # Only /data is owned by the container. Media ownership belongs to the host
    # and must not be rewritten here.
    chown -R app:app "$DATA_DIR"

    exec gosu app "$@"
fi

# Already started as an unprivileged user (e.g. `user:` in compose); the uid
# is whatever the operator configured.
exec "$@"
