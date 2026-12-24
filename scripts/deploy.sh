#!/usr/bin/env bash
# Safe production deployment script for EC2 (Docker Compose + automatic rollback).
#
# Required environment variables:
#   DEPLOY_DIR      Absolute path to the cloned backend Git repository root on EC2
#                   (must contain docker-compose.yml and .env)
#   TARGET_SHA      Exact Git commit SHA from origin/main that passed CI
#   SMOKE_TEST_URL  Public HTTPS base URL to verify (e.g. https://13.63.58.135 or https://api.example.com)
#
# Guarantees:
#   - Never overwrites or prints .env
#   - Never runs `docker compose down -v`
#   - Preserves PostgreSQL, Redis, static, and media volumes
#   - Automatically rolls back to the previous commit if build, health, or smoke tests fail

set -euo pipefail

: "${DEPLOY_DIR:?DEPLOY_DIR is required}"
: "${TARGET_SHA:?TARGET_SHA is required}"
: "${SMOKE_TEST_URL:?SMOKE_TEST_URL is required}"

if ! [[ "${TARGET_SHA}" =~ ^[0-9a-f]{40}$ ]]; then
  echo "ERROR: TARGET_SHA must be a full 40-character commit SHA." >&2
  exit 1
fi

if ! command -v python3 >/dev/null 2>&1; then
  echo "ERROR: python3 is required to validate SMOKE_TEST_URL and run smoke tests." >&2
  exit 1
fi

# Validate and normalize SMOKE_TEST_URL before touching Git or Docker.
SMOKE_TEST_URL="$(python3 - <<'PY'
import os
import sys
import urllib.parse

url = os.environ.get("SMOKE_TEST_URL", "").strip().rstrip("/")
if not url:
    print("ERROR: SMOKE_TEST_URL is empty.", file=sys.stderr)
    sys.exit(1)
if any(ch.isspace() for ch in url):
    print("ERROR: SMOKE_TEST_URL must not contain internal whitespace.", file=sys.stderr)
    sys.exit(1)

parsed = urllib.parse.urlparse(url)
if parsed.scheme.lower() != "https":
    print(
        f"ERROR: SMOKE_TEST_URL must start with https:// (got scheme '{parsed.scheme or 'none'}').",
        file=sys.stderr,
    )
    sys.exit(1)
if parsed.username is not None or parsed.password is not None:
    print("ERROR: SMOKE_TEST_URL must not include credentials or userinfo.", file=sys.stderr)
    sys.exit(1)
if parsed.query or parsed.fragment:
    print("ERROR: SMOKE_TEST_URL must not include query parameters or fragments.", file=sys.stderr)
    sys.exit(1)
if not parsed.hostname:
    print("ERROR: SMOKE_TEST_URL is missing a valid hostname.", file=sys.stderr)
    sys.exit(1)
try:
    port = parsed.port
except ValueError:
    print("ERROR: SMOKE_TEST_URL contains an invalid port.", file=sys.stderr)
    sys.exit(1)

host_part = f"[{parsed.hostname}]" if ":" in parsed.hostname else parsed.hostname
netloc = f"{host_part}:{port}" if port is not None else host_part
print(f"https://{netloc}{parsed.path}".rstrip("/"))
PY
)"
export SMOKE_TEST_URL

SMOKE_TEST_HOST="$(python3 - "${SMOKE_TEST_URL}" <<'PY'
import sys
import urllib.parse

print(urllib.parse.urlparse(sys.argv[1]).netloc)
PY
)"

echo "Smoke test configuration validated:"
echo "  HTTP scheme:      https"
echo "  WebSocket scheme: wss"
echo "  Target host:      ${SMOKE_TEST_HOST}"

HEALTH_TIMEOUT="${HEALTH_TIMEOUT:-120}"
COMPOSE_DIR="${DEPLOY_DIR}"
COMPOSE=(docker compose --project-directory "${COMPOSE_DIR}" -f "${COMPOSE_DIR}/docker-compose.yml" --profile nginx)

if [ ! -d "${DEPLOY_DIR}/.git" ]; then
  echo "ERROR: ${DEPLOY_DIR} is not a Git repository." >&2
  exit 1
fi

if [ ! -f "${COMPOSE_DIR}/docker-compose.yml" ]; then
  echo "ERROR: ${COMPOSE_DIR}/docker-compose.yml not found." >&2
  exit 1
fi

if [ ! -f "${COMPOSE_DIR}/.env" ]; then
  echo "ERROR: ${COMPOSE_DIR}/.env not found. Create it on EC2 before deploying." >&2
  exit 1
fi

cd "${DEPLOY_DIR}"

# Refuse to proceed if tracked files were modified directly on the server.
if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
  echo "ERROR: Tracked files have uncommitted changes in ${DEPLOY_DIR}. Clean them before deploying." >&2
  git status --short --untracked-files=no >&2
  exit 1
fi

PREVIOUS_SHA="$(git rev-parse HEAD)"
echo "Current commit: ${PREVIOUS_SHA}"
echo "Target commit:  ${TARGET_SHA}"

echo "Fetching origin/main..."
git fetch --prune origin main

# Ensure TARGET_SHA exists and is reachable from origin/main.
if ! git cat-file -e "${TARGET_SHA}^{commit}" 2>/dev/null; then
  echo "ERROR: Target commit ${TARGET_SHA} not found after fetching origin/main." >&2
  exit 1
fi
if ! git merge-base --is-ancestor "${TARGET_SHA}" origin/main; then
  echo "ERROR: Target commit ${TARGET_SHA} is not on origin/main." >&2
  exit 1
fi

wait_for_healthy() {
  local deadline=$((SECONDS + HEALTH_TIMEOUT))
  local services=("db" "redis" "backend" "nginx")

  while [ "${SECONDS}" -lt "${deadline}" ]; do
    local all_ok=1
    for svc in "${services[@]}"; do
      local cid
      cid="$("${COMPOSE[@]}" ps -q "${svc}" 2>/dev/null || true)"
      if [ -z "${cid}" ]; then
        all_ok=0
        break
      fi
      local status
      status="$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "${cid}" 2>/dev/null || echo "missing")"
      if [ "${status}" != "healthy" ]; then
        all_ok=0
        break
      fi
    done

    if [ "${all_ok}" -eq 1 ]; then
      echo "All required services are healthy."
      return 0
    fi
    sleep 3
  done

  echo "ERROR: Timed out waiting for services to become healthy." >&2
  "${COMPOSE[@]}" ps >&2 || true
  return 1
}

run_smoke_tests() {
  if [ -f "${COMPOSE_DIR}/scripts/smoke_test.py" ]; then
    echo "Executing smoke_test.py against https://${SMOKE_TEST_HOST} (WebSocket via wss://)..."
    python3 "${COMPOSE_DIR}/scripts/smoke_test.py" "${SMOKE_TEST_URL}"
  else
    echo "smoke_test.py not present in this commit; falling back to HTTPS /api/health/ check."
    curl -fsS "${SMOKE_TEST_URL%/}/api/health/" | grep -q '"database"[[:space:]]*:[[:space:]]*"ok"'
  fi
}

# Note: `deploy_commit` is called inside `if` conditions, where Bash disables
# `set -e`. Every step MUST explicitly return non-zero on failure so rollback
# triggers immediately instead of continuing into later steps.
deploy_commit() {
  local sha="$1"

  echo "Checking out ${sha}..."
  if ! git checkout --detach "${sha}"; then
    echo "ERROR: Failed to check out commit ${sha}." >&2
    return 1
  fi

  echo "Building backend image for ${sha}..."
  if ! "${COMPOSE[@]}" build backend; then
    echo "ERROR: Docker image build failed for ${sha}." >&2
    return 1
  fi

  echo "Updating Docker Compose stack for ${sha} (preserving all volumes)..."
  if ! "${COMPOSE[@]}" up -d --remove-orphans; then
    echo "ERROR: docker compose up failed for ${sha}." >&2
    return 1
  fi

  echo "Waiting for healthy containers..."
  if ! wait_for_healthy; then
    echo "ERROR: Health check timed out for ${sha}." >&2
    return 1
  fi

  echo "Running production smoke tests against https://${SMOKE_TEST_HOST} (wss:// for WebSocket)..."
  if ! run_smoke_tests; then
    echo "ERROR: Smoke tests failed for ${sha}." >&2
    return 1
  fi
}

rollback() {
  echo "=========================================="
  echo "DEPLOYMENT FAILED — INITIATING ROLLBACK"
  echo "Restoring previous commit: ${PREVIOUS_SHA}"
  echo "=========================================="
  "${COMPOSE[@]}" ps >&2 || true
  "${COMPOSE[@]}" logs --tail=40 backend nginx >&2 || true

  if [ "${PREVIOUS_SHA}" = "${TARGET_SHA}" ]; then
    echo "WARNING: Previous commit equals target commit (${PREVIOUS_SHA}); cannot roll back further." >&2
    return 1
  fi

  if ! git cat-file -e "${PREVIOUS_SHA}^{commit}" 2>/dev/null; then
    echo "CRITICAL: Previous commit ${PREVIOUS_SHA} is not available locally; cannot roll back automatically." >&2
    return 1
  fi

  if deploy_commit "${PREVIOUS_SHA}"; then
    echo "Rollback to ${PREVIOUS_SHA} succeeded and passed health + HTTPS/WSS smoke checks."
    echo "Active commit: $(git rev-parse HEAD)"
    return 0
  else
    echo "CRITICAL: Rollback to ${PREVIOUS_SHA} failed. Manual intervention required!" >&2
    echo "Active commit: $(git rev-parse HEAD 2>/dev/null || echo 'unknown')" >&2
    echo "All PostgreSQL and Redis volumes remain intact." >&2
    return 1
  fi
}

if deploy_commit "${TARGET_SHA}"; then
  echo "SUCCESS: Deployed ${TARGET_SHA} cleanly (previous: ${PREVIOUS_SHA})."
  "${COMPOSE[@]}" ps
else
  rollback || true
  exit 1
fi
