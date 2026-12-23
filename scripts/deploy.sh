#!/usr/bin/env bash
# Safe production deployment script for EC2 (Docker Compose + automatic rollback).
#
# Required environment variables:
#   DEPLOY_DIR      Absolute path to the cloned backend Git repository root on EC2
#                   (must contain docker-compose.yml and .env)
#   TARGET_SHA      Exact Git commit SHA from origin/main that passed CI
#   SMOKE_TEST_URL  Public base URL to verify (e.g. http://13.63.58.135 or https://api.example.com)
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
    python3 "${COMPOSE_DIR}/scripts/smoke_test.py" "${SMOKE_TEST_URL}"
  else
    echo "smoke_test.py not present in this commit; falling back to /api/health/ check."
    curl -fsS "${SMOKE_TEST_URL%/}/api/health/" | grep -q '"database"[[:space:]]*:[[:space:]]*"ok"'
  fi
}

deploy_commit() {
  local sha="$1"
  echo "Checking out ${sha}..."
  git checkout --detach "${sha}"

  echo "Building backend image..."
  "${COMPOSE[@]}" build backend

  echo "Updating Docker Compose stack (preserving all volumes)..."
  "${COMPOSE[@]}" up -d --remove-orphans

  echo "Waiting for healthy containers..."
  wait_for_healthy

  echo "Running production smoke tests against ${SMOKE_TEST_URL}..."
  run_smoke_tests
}

rollback() {
  echo "=========================================="
  echo "DEPLOYMENT FAILED — INITIATING ROLLBACK"
  echo "Restoring previous commit: ${PREVIOUS_SHA}"
  echo "=========================================="
  "${COMPOSE[@]}" ps >&2 || true
  "${COMPOSE[@]}" logs --tail=40 backend nginx >&2 || true

  if [ "${PREVIOUS_SHA}" = "${TARGET_SHA}" ]; then
    echo "WARNING: Previous commit equals target commit; cannot roll back further." >&2
    return 1
  fi

  if deploy_commit "${PREVIOUS_SHA}"; then
    echo "Rollback to ${PREVIOUS_SHA} succeeded and passed health + smoke checks."
  else
    echo "CRITICAL: Rollback to ${PREVIOUS_SHA} failed. Manual intervention required!" >&2
    echo "All PostgreSQL and Redis volumes remain intact." >&2
  fi
}

if deploy_commit "${TARGET_SHA}"; then
  echo "SUCCESS: Deployed ${TARGET_SHA} cleanly (previous: ${PREVIOUS_SHA})."
  "${COMPOSE[@]}" ps
else
  rollback
  exit 1
fi
