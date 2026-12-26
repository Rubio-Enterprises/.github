#!/usr/bin/env bash
# Shared by the repository-image and app-image Build Service clients. Sourced, never run.
#
# Every image build runs on one BuildKit daemon. cache_scope gives a build the cache of its own repository and of its own
# class of run, and no other. It sets CACHE_SCOPE and the array CACHE_ARGS. The array goes after the caller's build
# arguments, because Buildx takes the last value of a name.
#
# A run is trusted only if its event is one of those below and its ref is the default branch or a tag. Everything else is
# untrusted: pull requests, side branches, a checkout of another ref (BUILD_REF), and whatever this function does not know.
#
#   BUILDKIT_SYNTAX            the Dockerfile frontend pinned here, whatever the Dockerfile's `# syntax=` line names, because the
#                              frontend is what applies the other two. BuildKit documents `dockerfile.v0` for its built-in one,
#                              but Buildx 0.39.1 with BuildKit 0.35.2 looks for an image of that name
#   BUILDKIT_CACHE_MOUNT_NS    separates the cache mounts
#   BUILDKIT_SANDBOX_HOSTNAME  separates the layers of RUN steps: the host name is always part of a step's cache key. The id of a
#                              cache mount is not when the Dockerfile sets an id or a sharing mode, nor are the proxy arguments
#
# A scope is used as a host name, so it has at most 64 characters. It holds no slash: BuildKit joins namespace and mount id
# with one.
DOCKERFILE_FRONTEND=docker/dockerfile:1.29.0@sha256:572cebbc2b15e6f84c077742952674889cb63cd5e9b80abdffcbe587b6f19183
# shellcheck disable=SC2034 # read by the scripts that source this file, as is CACHE_ARGS
RESERVED_BUILD_ARGS=(BUILDKIT_SYNTAX BUILDKIT_CACHE_MOUNT_NS BUILDKIT_SANDBOX_HOSTNAME)

cache_scope() {
  local class=untrusted default='' hash
  local repository="${GITHUB_REPOSITORY:?}" event="${GITHUB_EVENT_NAME:-}" ref="${GITHUB_REF:-}"
  if [[ -r "${GITHUB_EVENT_PATH:-}" ]]; then
    default="$(jq --raw-output '.repository.default_branch // empty' "$GITHUB_EVENT_PATH" 2> /dev/null)" || default=''
  fi
  case "$event" in
  push | workflow_dispatch | schedule | release)
    if [[ "$ref" == refs/tags/?* || (-n "$default" && "$ref" == "refs/heads/$default") ]]; then class=trusted; fi
    ;;
  esac
  if [[ -n "${BUILD_REF:-}" && "$BUILD_REF" != "$ref" && "$BUILD_REF" != "${GITHUB_SHA:-}" ]]; then class=untrusted; fi
  hash="$(printf '%s' "${repository,,}" | sha256sum)"
  CACHE_SCOPE="$class-${hash:0:40}"
  # shellcheck disable=SC2034
  CACHE_ARGS=(
    --build-arg "BUILDKIT_SYNTAX=$DOCKERFILE_FRONTEND"
    --build-arg "BUILDKIT_CACHE_MOUNT_NS=$CACHE_SCOPE"
    --build-arg "BUILDKIT_SANDBOX_HOSTNAME=$CACHE_SCOPE"
  )
  printf 'Build cache: the %s scope of %s (%s)\n' "$class" "$repository" "$CACHE_SCOPE"
}
