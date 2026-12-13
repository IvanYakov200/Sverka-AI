#!/bin/sh
set -eu

# Оба стенда используют одно имя Compose-проекта на разных серверах.
export COMPOSE_PROJECT_NAME=docs-assistant-compose
digest=$(python3 -c 'import json; print(json.load(open("image.json"))["containerimage.digest"])')
export API_IMAGE="$CI_REGISTRY_IMAGE/api@$digest"
echo "Deploying $API_IMAGE to $CI_ENVIRONMENT_NAME"

# Удаляем временные данные входа после выполнения задания на Shell Runner.
DOCKER_CONFIG=$(mktemp -d)
export DOCKER_CONFIG
trap 'rm -rf "$DOCKER_CONFIG"' EXIT
printf '%s' "$CI_REGISTRY_PASSWORD" | docker login "$CI_REGISTRY" \
    --username "$CI_REGISTRY_USER" --password-stdin

docker compose config -q
llm=$(docker compose ps -q llm)
if [ -z "$llm" ] || [ "$(docker inspect --format '{{.State.Health.Status}}' "$llm")" != healthy ]; then
    echo "vLLM is not ready. Check docker compose ps and docker compose logs llm." >&2
    exit 1
fi

docker compose pull api
previous=$(docker compose ps -q api)
if [ -n "$previous" ]; then
    previous_image=$(docker inspect --format '{{.Image}}' "$previous")
    docker image tag "$previous_image" docs-assistant-api:rollback
fi

start_api() {
    docker compose up -d --no-deps --no-build --pull never --wait --wait-timeout 90 api
}

if start_api && python3 ci/smoke.py; then
    echo "Verified $API_IMAGE"
    exit 0
fi

if [ -n "$previous" ]; then
    echo "Deployment failed. Restoring the previous API image." >&2
    export API_IMAGE=docs-assistant-api:rollback
    start_api
else
    echo "First deployment failed. Stopping the failed API." >&2
    docker compose stop api
fi
exit 1
