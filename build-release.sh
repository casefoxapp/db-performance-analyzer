#!/bin/sh
# Builds the single-file download: release/dpa-<version>-docker.tar.gz
# It is a Docker image archive (app + complete source code under /app/source).
set -e
cd "$(dirname "$0")"
VERSION=$(sed -n 's/^VERSION = "\(.*\)"/\1/p' backend/app/config.py)
docker build -t "dpa:$VERSION" -t dpa:latest .
mkdir -p release
OUT="release/dpa-$VERSION-docker.tar.gz"
docker save "dpa:$VERSION" dpa:latest | gzip -9 > "$OUT"
(cd release && sha256sum "$(basename "$OUT")" > "$(basename "$OUT").sha256")
echo "Created $OUT ($(du -h "$OUT" | cut -f1))"
