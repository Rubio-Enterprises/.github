#!/usr/bin/env python3
"""Print the release tag an App Image is due, or nothing when it is not due.

Run it at the root of a full-history checkout of the default branch. It reads files and git
objects and runs no repository code (docs/reusable-workflows/tag-app-image.md).

Environment: VERSION_FILE with VERSION_PATTERN, or UPSTREAM_REPOSITORY; TAG_PREFIX; COUNTER;
PUBLISH_ON (change or version); IGNORE_PATHS. UPSTREAM_URL replaces the upstream clone URL.
"""

from fnmatch import fnmatchcase
import os
from pathlib import Path
import re
import subprocess
import sys

RELEASE = re.compile(r'v(\d+)\.(\d+)\.(\d+)')
VERSION = re.compile(r'\d+\.\d+\.\d+(?:-[0-9A-Za-z.]+)?')
# These two images reach only the dev and ci stages, and Renovate moves their digests every few days
STANDARDS = re.compile(r'(ghcr\.io/rubio-enterprises/(?:base|runner):main)@sha256:[0-9a-f]{64}')


def fail(message):
    print(f'::error::{message}', file=sys.stderr)
    sys.exit(1)


def git(*args):
    return subprocess.run(['git', *args], check=True, capture_output=True, text=True).stdout


def upstream_version(repository):
    """The newest upstream release the default branch contains."""
    url = os.environ.get('UPSTREAM_URL') or f'https://github.com/{repository}'
    # A namespace of its own: upstream tags must not mix with this repository's
    git('fetch', '--quiet', '--no-tags', url, '+refs/tags/v*:refs/upstream-tags/v*')
    names = git('for-each-ref', '--merged', 'HEAD', '--format=%(refname:lstrip=2)', 'refs/upstream-tags')
    releases = [tuple(map(int, match.groups())) for match in map(RELEASE.fullmatch, names.split()) if match]
    if not releases:
        fail(f'no release of {repository} is contained in the default branch')
    return '.'.join(map(str, max(releases)))


def file_version(path, pattern):
    found = set(re.findall(pattern, Path(path).read_text(), re.M))
    if len(found) != 1:
        fail(f'{path}: expected one version for {pattern!r}, found {sorted(found)}')
    return found.pop()


def content(ref, path):
    shown = subprocess.run(['git', 'show', f'{ref}:{path}'], capture_output=True, text=True)
    return STANDARDS.sub(r'\1', shown.stdout) if shown.returncode == 0 else None


def image_changes(tag, ignored):
    changed = git('diff', '--name-only', '--no-renames', '-z', tag, 'HEAD').split('\0')
    return [path for path in changed if path
            and not any(fnmatchcase(path, pattern) for pattern in ignored)
            and not (path.rsplit('/', 1)[-1] == 'Dockerfile' and content(tag, path) == content('HEAD', path))]


def main():
    env = os.environ
    prefix, counter, publish_on = env['TAG_PREFIX'], env.get('COUNTER', ''), env['PUBLISH_ON']
    if publish_on not in ('change', 'version'):
        fail(f'publish-on must be change or version, not {publish_on!r}')
    if publish_on == 'change' and not counter:
        fail('publish-on: change needs a counter')
    if bool(env.get('UPSTREAM_REPOSITORY')) == bool(env.get('VERSION_FILE')):
        fail('set exactly one of upstream-repository and version-file')
    version = (upstream_version(env['UPSTREAM_REPOSITORY']) if env.get('UPSTREAM_REPOSITORY')
               else file_version(env['VERSION_FILE'], env['VERSION_PATTERN']))
    if not VERSION.fullmatch(version):
        fail(f'{version!r} is not a release version')

    tags = git('tag', '--list').split()
    if not counter:
        if f'{prefix}{version}' not in tags:
            print(f'{prefix}{version}')
        return
    used = [int(match[1]) for match in
            (re.fullmatch(re.escape(f'{prefix}{version}{counter}') + r'(\d+)', tag) for tag in tags) if match]
    if publish_on == 'version':
        if not used:
            print(f'{prefix}{version}{counter}1')
        return
    nearest = subprocess.run(['git', 'describe', '--tags', '--abbrev=0', '--match', f'{prefix}*{counter}*', 'HEAD'],
                             capture_output=True, text=True).stdout.strip()
    if nearest and not image_changes(nearest, env.get('IGNORE_PATHS', '').split()):
        return
    print(f'{prefix}{version}{counter}{max(used, default=0) + 1}')


if __name__ == '__main__':
    main()
