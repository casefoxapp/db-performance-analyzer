#!/bin/sh
# One-step install / upgrade on Linux or macOS:  sh install.sh
set -e
cd "$(dirname "$0")"
if ! command -v docker >/dev/null 2>&1; then
  echo "Docker is not installed. See https://docs.docker.com/engine/install/" >&2; exit 1
fi
if ! docker compose version >/dev/null 2>&1; then
  echo "The Docker Compose plugin is missing. Install docker-compose-plugin." >&2; exit 1
fi
[ -f .env ] || cp .env.example .env
PORT=$(grep -E '^DPA_PORT=' .env | cut -d= -f2); PORT=${PORT:-9191}
echo "Building and starting Database Performance Analyzer..."
docker compose up -d --build dpa
printf "Waiting for the app"
i=0
until docker compose exec -T dpa python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8080/api/health')" >/dev/null 2>&1; do
  i=$((i+1)); [ $i -gt 60 ] && { echo; echo "The app did not start. Check: docker compose logs dpa" >&2; exit 1; }
  printf "."; sleep 2
done
echo
echo "Ready: open http://$(hostname -I 2>/dev/null | awk '{print $1}' || echo localhost):${PORT}"
echo "The first visitor creates the administrator account."
