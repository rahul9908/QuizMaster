#!/usr/bin/env sh
# The Quizmaster: one command to run it on macOS or Linux (needs only Docker).
#   ./start.sh          build and start, then open the app
#   ./start.sh stop     stop it (your quizzes are kept)
#   ./start.sh reset    stop it and delete all data
#   ./start.sh logs     follow the logs
#   ./start.sh test     run the test suite in Docker
set -eu
cd "$(dirname "$0")"

say() { printf '%s\n' "$*"; }
fail() { printf 'Error: %s\n' "$*" >&2; exit 1; }

command -v docker >/dev/null 2>&1 || fail "Docker is not installed. Get it from https://docs.docker.com/get-docker/"
docker info >/dev/null 2>&1 || fail "Docker is installed but not running. Start Docker (Docker Desktop on macOS), then run this again."
docker compose version >/dev/null 2>&1 || fail "Docker Compose v2 is missing. Update Docker (Compose v2.24 or newer)."

case "${1:-start}" in
  stop)  docker compose down; say "Stopped. Your quizzes are kept."; exit 0 ;;
  reset) docker compose down -v; say "Stopped and all data deleted."; exit 0 ;;
  logs)  exec docker compose logs -f ;;
  test)  docker compose build backend && exec docker compose run --rm --no-deps backend python -m pytest -q ;;
  start) ;;
  *) fail "unknown command '$1' (use: start, stop, reset, logs, test)" ;;
esac

if [ ! -f .env ]; then
  cp .env.example .env
  say "Created .env from .env.example (no keys yet: demo mode). Add your keys there any time, then run ./start.sh again."
fi

PORT=$(grep -E '^PORT=' .env 2>/dev/null | tail -n1 | cut -d= -f2 | tr -d ' "\r')
PORT=${PORT:-8080}
export PORT
URL="http://localhost:$PORT"

say "Building and starting The Quizmaster (the first time takes a few minutes)..."
docker compose up -d --build

say "Waiting for the app to be ready..."
i=0
until curl -fsS "$URL/api/health" >/dev/null 2>&1 || wget -q -O /dev/null "$URL/api/health" 2>/dev/null; do
  i=$((i + 1))
  if [ "$i" -gt 90 ]; then
    docker compose ps
    fail "the app did not become ready in 3 minutes. See: ./start.sh logs"
  fi
  sleep 2
done

say ""
say "The Quizmaster is running at $URL"
say "Stop it with: ./start.sh stop"
if command -v open >/dev/null 2>&1; then open "$URL" >/dev/null 2>&1 || true
elif command -v xdg-open >/dev/null 2>&1; then xdg-open "$URL" >/dev/null 2>&1 || true
fi
