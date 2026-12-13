#!/bin/sh
# Runs the app as the unprivileged "dpa" user. When started as root, first make sure the data
# volume belongs to that user (volumes from v0.1 were written as root).
set -e
if [ "$(id -u)" = "0" ]; then
  chown -R dpa:dpa /data 2>/dev/null || true
  exec setpriv --reuid=dpa --regid=dpa --init-groups "$@"
fi
exec "$@"
