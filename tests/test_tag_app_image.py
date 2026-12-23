"""The App Image release tagger: the tag it picks, on real repositories, and who holds the App token."""

import os
from pathlib import Path
import re
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'scripts/next-app-image-tag.py'
TEXT = (ROOT / '.github/workflows/tag-app-image.yml').read_text()
IGNORED = re.search(r'(?ms)ignore-paths:.*?default: \|\n(.*?)^    outputs:', TEXT)[1]
BASE = 'FROM ghcr.io/rubio-enterprises/base:main@sha256:{} AS dev\n'
SERVER = 'FROM ghcr.io/music-assistant/server:{}@sha256:' + 'c' * 64 + '\n'
MUSIC = {'VERSION_FILE': 'Dockerfile', 'COUNTER': '.post', 'PUBLISH_ON': 'version',
         'VERSION_PATTERN': r'^FROM ghcr\.io/music-assistant/server:(\S+)@sha256:'}
GROCY = {'VERSION_FILE': 'pyproject.toml', 'COUNTER': '-rubio.', 'VERSION_PATTERN': r'^version = "([^"]+)"$'}


class Repo:
    def __init__(self, path):
        self.path = path
        path.mkdir()
        self.git('init', '-q', '-b', 'main')

    def git(self, *args):
        identity = ['-c', 'user.name=t', '-c', 'user.email=t@example.com', '-c', 'commit.gpgsign=false',
                    '-c', 'tag.gpgsign=false']
        return subprocess.run(['git', *identity, *args], cwd=self.path, check=True, capture_output=True, text=True)

    def commit(self, tag=None, **files):
        for name, text in files.items():
            path = self.path / name.replace('__', '/').replace('_', '.')
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        self.git('add', '-A')
        self.git('commit', '-q', '--allow-empty', '-m', 'change')
        if tag:
            self.git('tag', tag)

    def next(self, **env):
        settings = {'TAG_PREFIX': 'v', 'PUBLISH_ON': 'change', 'IGNORE_PATHS': IGNORED, **env}
        return subprocess.run([sys.executable, SCRIPT], cwd=self.path, capture_output=True, text=True,
                              env={'PATH': os.environ['PATH'], 'HOME': str(self.path), **settings})

    def tag(self, **env):
        result = self.next(**env)
        assert result.returncode == 0, result.stderr
        return result.stdout.strip()


@pytest.fixture
def repo(tmp_path):
    return Repo(tmp_path / 'repo')


def test_a_new_base_version_is_tagged_once(repo):
    repo.commit('v2.10.1.post14', Dockerfile=BASE.format('a' * 64) + SERVER.format('2.10.1'))
    assert repo.tag(**MUSIC) == ''
    repo.commit(Dockerfile=BASE.format('b' * 64) + SERVER.format('2.10.1'), src__plugin_py='changed')
    assert repo.tag(**MUSIC) == ''
    repo.commit(Dockerfile=BASE.format('b' * 64) + SERVER.format('2.11.1'))
    assert repo.tag(**MUSIC) == 'v2.11.1.post1'
    repo.git('tag', 'v2.11.1.post1')
    assert repo.tag(**MUSIC) == ''


def test_changed_image_inputs_take_the_next_number(repo):
    repo.commit('v0.2.0-rubio.9', pyproject_toml='version = "0.2.0"\n', uv_lock='1')
    repo.commit('v0.2.0-rubio.10', uv_lock='2')
    assert repo.tag(**GROCY) == ''
    repo.commit(uv_lock='3')
    assert repo.tag(**GROCY) == 'v0.2.0-rubio.11'


@pytest.mark.parametrize('path', ['README_md', 'docs__guide_md', 'image__mise_lock', 'tests__test_a_py', 'bin__test_sh',
                                  'renovate_json'])
def test_files_that_never_reach_the_image_are_not_due(repo, path):
    repo.commit('v0.2.0-rubio.1', pyproject_toml='version = "0.2.0"\n')
    repo.commit(**{path: 'new'})
    assert repo.tag(**GROCY) == ''


def test_only_the_standards_digests_of_a_dockerfile_are_overlooked(repo):
    runtime = 'FROM python:3.15.3-slim@sha256:{}\n'
    repo.commit('v0.2.0-rubio.1', pyproject_toml='version = "0.2.0"\n',
                Dockerfile=BASE.format('a' * 64) + runtime.format('d' * 64))
    repo.commit(Dockerfile=BASE.format('b' * 64) + runtime.format('d' * 64))
    assert repo.tag(**GROCY) == ''
    repo.commit(Dockerfile=BASE.format('b' * 64) + runtime.format('e' * 64))
    assert repo.tag(**GROCY) == 'v0.2.0-rubio.2'


def test_a_removed_or_renamed_input_is_due(repo):
    repo.commit('v0.2.0-rubio.1', pyproject_toml='version = "0.2.0"\n', src__a_py='same text')
    repo.git('mv', 'src/a.py', 'README.md')
    repo.commit()
    assert repo.tag(**GROCY) == 'v0.2.0-rubio.2'


def test_upstream_anchor_is_the_newest_release_main_contains(tmp_path):
    upstream = Repo(tmp_path / 'upstream')
    upstream.commit('v0.33.1', app='1')
    upstream.git('tag', 'android/v9.0.0')
    fork = Repo(tmp_path / 'fork')
    fork.git('pull', '-q', '--no-tags', str(upstream.path), 'main')
    # 0.35.0 numbers one to seven were used before upstream had that release
    fork.commit('v0.35.0.post7', fork='1')
    fork.commit('v0.33.1.post19', fork='2')
    fork.commit(fork='3')
    upstream.commit('v0.35.0', app='2')
    upstream.commit('v0.36.0-beta.1', app='3')
    settings = {'UPSTREAM_REPOSITORY': 'o/upstream', 'UPSTREAM_URL': str(upstream.path), 'COUNTER': '.post'}
    assert fork.tag(**settings) == 'v0.33.1.post20'
    fork.git('pull', '-q', '--no-tags', '--no-rebase', '--no-edit', str(upstream.path), 'main')
    assert fork.tag(**settings) == 'v0.35.0.post8'
    assert 'v0.35.0' not in fork.git('tag', '--list').stdout.split()


def test_a_tag_without_a_counter_is_the_version_itself(repo):
    crate = {'VERSION_FILE': 'package.json', 'VERSION_PATTERN': r'^  "version": "([^"]+)",$',
             'TAG_PREFIX': 'crate-cli-v', 'PUBLISH_ON': 'version'}
    repo.commit(package_json='{\n  "version": "0.5.2-rubio.12",\n}')
    assert repo.tag(**crate) == 'crate-cli-v0.5.2-rubio.12'
    repo.git('tag', 'crate-cli-v0.5.2-rubio.12')
    assert repo.tag(**crate) == ''


@pytest.mark.parametrize(('files', 'env', 'message'), [
    ({'pyproject_toml': 'name = "x"\n'}, GROCY, 'expected one version'),
    ({'pyproject_toml': 'version = "1.0.0"\nversion = "2.0.0"\n'}, GROCY, 'expected one version'),
    ({'pyproject_toml': 'version = "1.0.0; id"\n'}, GROCY, 'is not a release version'),
    ({'a': ''}, {**GROCY, 'UPSTREAM_REPOSITORY': 'o/r'}, 'exactly one of'),
    ({'a': ''}, {**GROCY, 'COUNTER': ''}, 'needs a counter'),
    ({'a': ''}, {**GROCY, 'PUBLISH_ON': 'always'}, 'must be change or version'),
])
def test_a_wrong_setup_fails_without_a_tag(repo, files, env, message):
    repo.commit(**files)
    result = repo.next(**env)
    assert result.returncode == 1 and result.stdout == '' and message in result.stderr


def test_only_the_tag_step_holds_the_app_token():
    steps = TEXT.split('    steps:\n', 1)[1]
    assert steps.count('steps.app-token.outputs.token') == 1
    push = steps.split('- name: Push the tag\n', 1)[1].split('      # A failed publication', 1)[0]
    assert 'steps.app-token.outputs.token' in push and '-f "sha=$GITHUB_SHA"' in push
    assert steps.count('persist-credentials: false') == steps.count('actions/checkout@') == 2
    assert "if: github.ref == 'refs/heads/main'" in TEXT
    assert 'permission-contents: write' in steps and steps.count('permission-') == 1
