#!/bin/bash
# Unpack into $1 the @rubio-enterprises/standards package for the base the repository's
# Dockerfile names: a release tag gives that version, and main gives the newest release.
set -euo pipefail

destination="${1:?destination directory is required}"
: "${GITHUB_TOKEN?GitHub token for package access must be set}"
image="$(awk '/^FROM ghcr.io\/rubio-enterprises\/base:/ { print $2; exit }' Dockerfile)"
test -n "$image"
version="${image%@*}"
version="${version##*:}"
case "$version" in main) version=latest ;; v*) version="${version#v}" ;; esac
work=$(mktemp -d "${RUNNER_TEMP:?}/standards-package.XXXXXX")
trap 'rm -rf "$work"' EXIT
# npm expands the token placeholder from its environment
NODE_AUTH_TOKEN="$GITHUB_TOKEN" env \
	'npm_config_@rubio-enterprises:registry=https://npm.pkg.github.com' \
	"npm_config_//npm.pkg.github.com/:_authToken=\${NODE_AUTH_TOKEN}" \
	npm pack "@rubio-enterprises/standards@$version" --ignore-scripts --pack-destination "$work" >/dev/null
mkdir -p "$destination"
tar -xzf "$work/"*.tgz -C "$destination" --strip-components=1
