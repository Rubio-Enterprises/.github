#!/usr/bin/env bash
# Runs tests/test_build_cache_scope.py against a throwaway BuildKit and registry. Needs Docker, just and a GHCR login.
#
#   tests/build-cache/run.sh [unittest arguments]
#   ACTIONS_REF=origin/main tests/build-cache/run.sh    the scripts of another commit, to compare
#
# BUILDKIT_VERSION must follow the Build Service's release (mac-dev-playbook, cue/incus/services_build_service.cue).
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."
version="${BUILDKIT_VERSION:-v0.35.2}"
name="build-cache-test-$$"
mkdir -p .cache
actions="$(mktemp -d "$PWD/.cache/build-cache.XXXXXX")"
cleanup() {
  docker rm --force --volumes "$name-buildkit" "$name-registry" "$name-client" "$name-cli" "$name-crane" > /dev/null 2>&1 || true
  docker network rm "$name" > /dev/null 2>&1 || true
  rm -rf "$actions"
}
trap cleanup EXIT

if [[ -n "${ACTIONS_REF:-}" ]]; then git archive "$ACTIONS_REF" actions | tar -x -C "$actions"; else cp -R actions "$actions/"; fi

docker network create "$name" > /dev/null
docker run --detach --name "$name-registry" --network "$name" --network-alias registry.local --memory 256m --env REGISTRY_HTTP_ADDR=:80 registry:2 > /dev/null
docker run --detach --name "$name-buildkit" --network "$name" --network-alias buildkit --memory 1536m --privileged --entrypoint sh \
  "moby/buildkit:$version" -c 'mkdir -p /etc/buildkit
    printf "[registry.\"registry.local\"]\n  http = true\n" > /etc/buildkit/buildkitd.toml
    exec buildkitd --addr tcp://0.0.0.0:1234' > /dev/null

# The client is the dev image with the Docker CLI, Buildx and crane added
just build-dev > /dev/null 2>&1
GIT_COMMON_DIR="$(git rev-parse --path-format=absolute --git-common-dir)"
image="$(REPO_DIR="$PWD" GIT_COMMON_DIR="$GIT_COMMON_DIR" docker compose config --images dev)"
docker run --detach --name "$name-client" --network "$name" --memory 512m --user root --volume "$PWD:$PWD:ro" --workdir "$PWD" \
  --env BUILD_CACHE_TEST_BUILDER=tcp://buildkit:1234 --env BUILD_CACHE_TEST_REGISTRY=registry.local \
  --env "BUILD_CACHE_TEST_ACTIONS=$actions/actions" --env PYTHONDONTWRITEBYTECODE=1 "$image" sleep infinity > /dev/null
docker create --name "$name-cli" docker:29.9.2-cli > /dev/null
docker create --name "$name-crane" gcr.io/go-containerregistry/crane:v0.22.1 > /dev/null
docker cp "$name-cli:/usr/local/bin/docker" - | docker cp - "$name-client:/usr/local/bin"
docker cp "$name-cli:/usr/local/libexec/docker" - | docker cp - "$name-client:/usr/local/libexec"
docker cp "$name-crane:/ko-app/crane" - | docker cp - "$name-client:/usr/local/bin"

inside() { docker exec "$name-client" "$@" < /dev/null; }
for repository in base runner; do
  inside crane --insecure copy --platform linux/amd64 busybox:1.37 "registry.local/rubio-enterprises/$repository:main"
done
for _ in $(seq 30); do
  if docker exec "$name-buildkit" buildctl --addr tcp://127.0.0.1:1234 debug workers > /dev/null 2>&1; then break; fi
  sleep 1
done
echo "BuildKit $version, scripts of ${ACTIONS_REF:-the working tree}"
if [[ "$#" -eq 0 ]]; then set -- tests.test_build_cache_scope; fi
inside python3 -m unittest "$@"
