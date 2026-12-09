"""The Test Gate's path through standards test-gate, its proof manifests and its fallback."""
import json
import os
import shutil
import subprocess
import sys
import tarfile

import pytest

from test_test_gate import ROOT, WORKFLOW, junit, run_shell, scripts, step

LINUX, MACOS = 'test-gate-linux', 'test-gate-macos'
CONCERNS = ('test', 'typecheck', 'test-e2e', 'package')
MANIFEST = json.dumps({'version': 1, 'issue': 1, 'tests': [{'name': 'a regression test'}]}, indent=2) + '\n'
MISSING_COMMAND = ("::error::.proof/146.json needs standards test-gate, which this repository's base "
                   'image does not have yet; merge the base image update first')


def outputs(text):
    return dict(line.split('=', 1) for line in text.splitlines())


def git(root, *args):
    return subprocess.run(['git', *args], cwd=root, check=True, capture_output=True, text=True).stdout.strip()


def commit(root, message, files=(), removed=(), renamed=()):
    for name, text in dict(files).items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    for name in removed:
        git(root, 'rm', '-q', name)
    for old, new in renamed:
        git(root, 'mv', old, new)
    git(root, 'add', '-A')
    git(root, 'commit', '-q', '--allow-empty', '-m', message)
    return git(root, 'rev-parse', 'HEAD')


def pull_request(root, base_files, change):
    """Build main, a pull request branch, and the merge commit GitHub checks out for it."""
    root.mkdir(exist_ok=True)
    git(root, 'init', '-q', '-b', 'main')
    git(root, 'config', 'user.email', 'ci@example.com')
    git(root, 'config', 'user.name', 'CI')
    commit(root, 'base', {'src/app.txt': 'one\n', **base_files})
    git(root, 'checkout', '-q', '-b', 'change')
    commit(root, 'change', **change)
    git(root, 'checkout', '-q', 'main')
    # main moves on after the branch, with a manifest the pull request did not add
    base = commit(root, 'later', {'src/later.txt': 'later\n', '.proof/300.json': MANIFEST})
    head = git(root, 'rev-parse', 'change')
    git(root, 'checkout', '-q', '--detach', 'main')
    git(root, 'merge', '-q', '--no-ff', '-m', 'merge', 'change')
    return base, head


def find(root, job, **env):
    result, text = run_shell('Find proof manifests', root, job=job, **env)
    return result, outputs(text).get('manifests')


PROOF = {'.proof/120.json': MANIFEST, '.proof/12.json': MANIFEST.replace('1,', '12,')}
CHANGES = {
    'adds a manifest': ({}, {'files': {'.proof/146.json': MANIFEST}}, '.proof/146.json'),
    'changes only code': (PROOF, {'files': {'src/app.txt': 'two\n'}}, ''),
    'changes a manifest': (PROOF, {'files': {'.proof/120.json': MANIFEST.replace('test', 'case')}},
                           '.proof/120.json'),
    'deletes a manifest': (PROOF, {'removed': ['.proof/120.json']}, ''),
    'renames a manifest': ({'.proof/12.json': MANIFEST}, {'renamed': [('.proof/12.json', '.proof/120.json')]},
                           '.proof/120.json'),
    'adds two manifests': ({}, {'files': {'.proof/146.json': MANIFEST, '.proof/150.json': MANIFEST}},
                           '.proof/146.json .proof/150.json'),
    'adds other files under .proof': ({}, {'files': {'.proof/README.md': '# Proof\n',
                                                     '.proof/old/7.json': MANIFEST}}, ''),
}


@pytest.mark.parametrize('job', [LINUX, MACOS])
@pytest.mark.parametrize('case', list(CHANGES))
def test_a_pull_request_passes_the_manifests_it_adds_changes_or_renames(tmp_path, job, case):
    base_files, change, expected = CHANGES[case]
    base, _ = pull_request(tmp_path / 'repository', base_files, change)
    result, manifests = find(tmp_path / 'repository', job, GITHUB_EVENT_NAME='pull_request',
                             PULL_REQUEST_BASE=base)
    assert result.returncode == 0, result.stderr
    assert manifests == expected
    assert f'Proof manifests to check: {expected or "none"}' in result.stdout


@pytest.mark.parametrize('job', [LINUX, MACOS])
def test_a_pull_request_head_checkout_compares_with_its_merge_base(tmp_path, job):
    root = tmp_path / 'repository'
    base, head = pull_request(root, {}, {'files': {'.proof/146.json': MANIFEST}})
    git(root, 'checkout', '-q', '--detach', head)
    result, manifests = find(root, job, GITHUB_EVENT_NAME='pull_request', PULL_REQUEST_BASE=base)
    assert result.returncode == 0, result.stderr
    assert manifests == '.proof/146.json'


@pytest.mark.parametrize('job', [LINUX, MACOS])
def test_a_merge_group_passes_the_manifests_of_its_pull_requests(tmp_path, job):
    root = tmp_path / 'repository'
    base, _ = pull_request(root, {}, {'files': {'.proof/146.json': MANIFEST}})
    result, manifests = find(root, job, GITHUB_EVENT_NAME='merge_group', MERGE_GROUP_BASE=base)
    assert result.returncode == 0, result.stderr
    assert manifests == '.proof/146.json'


@pytest.mark.parametrize('job', [LINUX, MACOS])
@pytest.mark.parametrize('event', [
    {'GITHUB_EVENT_NAME': 'push'},
    {'GITHUB_EVENT_NAME': 'workflow_dispatch'},
    {'GITHUB_EVENT_NAME': 'pull_request', 'QUALIFICATION_REPOSITORY': 'org-ops'},
])
def test_a_push_or_a_qualification_passes_no_manifest(tmp_path, job, event):
    root = tmp_path / 'repository'
    base, _ = pull_request(root, {}, {'files': {'.proof/146.json': MANIFEST}})
    result, manifests = find(root, job, PULL_REQUEST_BASE=base, **event)
    assert result.returncode == 0, result.stderr
    assert manifests == ''


@pytest.mark.parametrize('name', ['.proof/abc.json', '.proof/0.json', '.proof/1 2.json', '.proof/-1.json'])
def test_a_misnamed_manifest_fails_the_leg(tmp_path, name):
    root = tmp_path / 'repository'
    base, _ = pull_request(root, {}, {'files': {name: MANIFEST}})
    result, manifests = find(root, LINUX, GITHUB_EVENT_NAME='pull_request', PULL_REQUEST_BASE=base)
    assert result.returncode == 1
    assert manifests is None
    assert 'a proof manifest is named .proof/<issue>.json' in result.stdout


@pytest.mark.parametrize('job', [LINUX, MACOS])
def test_an_opted_out_gate_refuses_the_manifests_it_cannot_check(tmp_path, job):
    policy = tmp_path / '.github/standards.toml'
    policy.parent.mkdir()
    policy.write_text('[test-gate]\noff = """documentation\n  only"""\n')
    result, _ = run_shell('Refuse proof manifests an opted-out Test Gate cannot check', tmp_path, job=job,
                          MANIFESTS='.proof/146.json .proof/150.json', CI_IMAGE='false')
    assert result.returncode == 1
    assert result.stdout.splitlines() == [
        '::error::.proof/146.json cannot be checked: the Test Gate is opted out (documentation only)',
        '::error::.proof/150.json cannot be checked: the Test Gate is opted out (documentation only)',
    ]
    refuse = step('Refuse proof manifests an opted-out Test Gate cannot check', job)
    assert refuse['if'] == "steps.policy.outputs.opted-out == 'true' && steps.manifests.outputs.manifests != ''"


def fake(directory, name, code=0):
    """A command that records its arguments and the variables the tests look at."""
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_text(f'''#!{sys.executable}
import json, os, sys
with open(os.environ['CALLS'], 'a') as stream:
    stream.write(json.dumps({{'command': {name!r}, 'args': sys.argv[1:],
                             'STANDARDS_PYTHON': os.environ.get('STANDARDS_PYTHON'),
                             'JUST_EXPORT': os.environ.get('JUST_EXPORT'),
                             'PATH': os.environ['PATH']}}) + '\\n')
sys.exit(int(os.environ.get('FAKE_EXIT', {code})))
''')
    path.chmod(0o755)
    return path


def calls(root):
    path = root / 'calls'
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def with_fakes(root, *names, code=0):
    for name in names:
        fake(root / 'fake', name, code)
    # Run Lifecycle Scripts pipes the command through the annotator the job stages
    shutil.copyfile(ROOT / 'scripts/test-gate-annotate.py', root / 'test-gate-annotate.py')
    return {'CALLS': str(root / 'calls'), 'PATH': f'{root / "fake"}:{os.environ["PATH"]}'}


@pytest.mark.parametrize(('image', 'shape', 'call'), [
    ('true', '', ['standards', 'test-gate', '--help']),
    ('false', '', ['just', 'exec', 'standards', 'test-gate', '--help']),
    ('false', 'macos', ['just', 'exec', 'standards', 'test-gate', '--help']),
])
@pytest.mark.parametrize('code', [0, 2])
def test_a_linux_leg_asks_its_repository_environment_for_the_command(tmp_path, image, shape, call, code):
    env = with_fakes(tmp_path, 'standards', 'just', code=code)
    result, text = run_shell('Find standards test-gate', tmp_path, CI_IMAGE=image, SHAPE=shape, **env)
    assert result.returncode == 0, result.stderr
    assert outputs(text) == {'available': 'true' if code == 0 else 'false'}
    assert [[c['command'], *c['args']] for c in calls(tmp_path)] == [call]


@pytest.mark.parametrize(('image', 'shape', 'prefix'), [
    ('true', '', ['standards']),
    ('false', '', ['just', 'exec', 'standards']),
    ('false', 'macos', ['just', 'exec', 'standards']),
])
@pytest.mark.parametrize('code', [0, 1, 2])
def test_the_command_decides_a_linux_leg_in_one_call(tmp_path, image, shape, prefix, code):
    scripts(tmp_path)
    env = with_fakes(tmp_path, 'standards', 'just', code=code)
    result, text = run_shell('Run Lifecycle Scripts', tmp_path, CI_IMAGE=image, SHAPE=shape, GATE_COMMAND='true',
                             MANIFESTS='.proof/146.json .proof/150.json', **env)
    assert result.returncode == code, result.stderr
    assert [[c['command'], *c['args']] for c in calls(tmp_path)] == [
        [*prefix, 'test-gate', '--manifest', '.proof/146.json', '--manifest', '.proof/150.json']]
    assert not (tmp_path / 'ran').exists()
    # The artifact names and the package upload stay as they were
    assert outputs(text) == {'concerns': ' test test-e2e', 'artifact-concerns': '-'.join(CONCERNS),
                             'package': 'true'}


@pytest.mark.parametrize('job', [LINUX, MACOS])
def test_the_commands_output_is_grouped_and_its_result_annotated(tmp_path, job):
    scripts(tmp_path)
    (tmp_path / 'bin/just').unlink()
    (tmp_path / 'justfile').write_text('test:\n    bin/test.sh\n')
    # The CI Image calls standards itself; the macOS Shape runs it under the real just
    env = with_fakes(tmp_path)
    command = tmp_path / 'fake/standards'
    command.parent.mkdir()
    command.write_text(f'''#!{sys.executable}
import json, os, sys
print('== bin/test.sh', flush=True)
print('1 failed')
os.makedirs('reports', exist_ok=True)
json.dump({{'concerns': [], 'problems': ['bin/test.sh exited 1']}}, open('reports/test-gate.json', 'w'))
print('test-gate: bin/test.sh exited 1')
sys.exit(1)
''')
    command.chmod(0o755)
    if job == LINUX:
        env['CI_IMAGE'] = 'true'
    result, _ = run_shell('Run Lifecycle Scripts', tmp_path, job=job, GATE_COMMAND='true', MACOS_CONCERNS='',
                          STANDARDS_COMMAND=str(command), **env)
    assert result.returncode == 1
    lines = result.stdout.splitlines()
    if job == MACOS:
        # just --command reports the failed command after it
        assert lines.pop(5).startswith('error: command `env`')
    assert lines == [
        '::group::bin/test.sh', '== bin/test.sh', '1 failed', '::endgroup::',
        'test-gate: bin/test.sh exited 1', '::error::bin/test.sh exited 1']


def test_without_manifests_or_a_package_the_command_runs_bare(tmp_path):
    scripts(tmp_path)
    (tmp_path / 'bin/package.sh').unlink()
    env = with_fakes(tmp_path, 'standards')
    result, text = run_shell('Run Lifecycle Scripts', tmp_path, CI_IMAGE='true', GATE_COMMAND='true', **env)
    assert result.returncode == 0, result.stderr
    assert [c['args'] for c in calls(tmp_path)] == [['test-gate']]
    assert outputs(text) == {'concerns': ' test test-e2e', 'artifact-concerns': 'test-typecheck-test-e2e'}


@pytest.mark.parametrize('job', [LINUX, MACOS])
def test_without_the_command_a_manifest_fails_the_leg_before_any_concern(tmp_path, job):
    scripts(tmp_path)
    result, _ = run_shell('Run Lifecycle Scripts', tmp_path, job=job, CI_IMAGE='true', GATE_COMMAND='false',
                          MACOS_CONCERNS='', MANIFESTS='.proof/146.json',
                          PATH=f'{tmp_path / "bin"}:{os.environ["PATH"]}')
    assert result.returncode == 1
    assert MISSING_COMMAND in result.stdout.splitlines()
    assert not (tmp_path / 'ran').exists()


@pytest.mark.parametrize('job', [LINUX, MACOS])
@pytest.mark.parametrize('available', ['false', ''])
def test_without_the_command_the_leg_runs_todays_gate(tmp_path, job, available):
    runs = {}
    for name, value in (('today', None), ('fallback', available)):
        root = tmp_path / name
        root.mkdir()
        scripts(root)
        extra = {} if value is None else {'GATE_COMMAND': value, 'MANIFESTS': ''}
        result, text = run_shell('Run Lifecycle Scripts', root, job=job, CI_IMAGE='true', MACOS_CONCERNS='',
                                 PATH=f'{root / "bin"}:{os.environ["PATH"]}', **extra)
        assert result.returncode == 0, result.stderr
        runs[name] = ((root / 'ran').read_text(), outputs(text))
        assert junit(root, outputs(text)['concerns']).returncode == 0
    assert runs['fallback'] == runs['today']


def package_tarball(path, command_code=0, with_command=True):
    package = path.parent / 'package-tree/package'
    (package / 'mise').mkdir(parents=True)
    (package / 'mise/standards.toml').write_text('[tools]\n')
    if with_command:
        command = fake(package / 'bin', 'standards', command_code)
        assert command.exists()
    with tarfile.open(path, 'w:gz') as stream:
        stream.add(package, arcname='package')
    return path


def npm(root, archive, code=0):
    directory = root / 'fake'
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / 'npm'
    path.write_text(f'''#!{sys.executable}
import json, os, pathlib, shutil, sys
with open(os.environ['CALLS'], 'a') as stream:
    stream.write(json.dumps({{'command': 'npm', 'args': sys.argv[1:],
                             'token': os.environ.get('NODE_AUTH_TOKEN')}}) + '\\n')
if {code}:
    sys.exit({code})
destination = sys.argv[sys.argv.index('--pack-destination') + 1]
shutil.copyfile({str(archive)!r}, pathlib.Path(destination) / 'rubio-enterprises-standards.tgz')
''')
    path.chmod(0o755)


def macos_probe(root, **env):
    shutil.copyfile(ROOT / 'actions/macos-tools/standards-package.sh', root / 'standards-package.sh')
    (root / 'Dockerfile').write_text(f'FROM ghcr.io/rubio-enterprises/base:v8.1.0@sha256:{"c" * 64} AS dev\n')
    base = {'CALLS': str(root / 'calls'), 'GITHUB_TOKEN': 'fixture-token', 'CANDIDATE_SOURCE': '',
            'PATH': f'{root / "fake"}:{os.environ["PATH"]}'}
    result, text = run_shell('Find standards test-gate', root, job=MACOS, **{**base, **env})
    return result, outputs(text)


@pytest.mark.parametrize(('with_command', 'code', 'available'), [(True, 0, 'true'), (True, 2, 'false'),
                                                                   (False, 0, 'false')])
def test_a_macos_shape_fetches_the_package_its_dockerfile_names(tmp_path, with_command, code, available):
    npm(tmp_path, package_tarball(tmp_path / 'standards.tgz', code, with_command))
    result, values = macos_probe(tmp_path)
    assert result.returncode == 0, result.stderr
    command = tmp_path / 'standards-package/bin/standards'
    assert values == {'available': available, 'command': str(command)}
    pack, *probe = calls(tmp_path)
    assert pack['args'][:3] == ['pack', '@rubio-enterprises/standards@8.1.0', '--ignore-scripts']
    assert pack['token'] == 'fixture-token'
    assert 'fixture-token' not in result.stdout + result.stderr
    if with_command:
        assert [(c['args'], c['STANDARDS_PYTHON']) for c in probe] == [(['test-gate', '--help'], sys.executable)]


def test_a_macos_shape_without_the_package_keeps_todays_gate(tmp_path):
    npm(tmp_path, tmp_path / 'absent.tgz', code=1)
    result, values = macos_probe(tmp_path)
    assert result.returncode == 0, result.stderr
    assert values['available'] == 'false'
    assert '::notice::the standards package could not be fetched' in result.stdout


def test_a_macos_release_candidate_runs_the_command_from_its_source(tmp_path):
    source = tmp_path / 'gate-source'
    fake(source / 'bin', 'standards')
    result, values = macos_probe(tmp_path, CANDIDATE_SOURCE=str(source))
    assert result.returncode == 0, result.stderr
    assert values == {'available': 'true', 'command': str(source / 'bin/standards')}
    assert [c['args'] for c in calls(tmp_path)] == [['test-gate', '--help']]
    command = step('Find standards test-gate', MACOS)
    install = step('Install mise if missing on macOS', MACOS)
    assert command['env']['CANDIDATE_SOURCE'] == install['with']['standards-source']
    assert 'gate-source' in step('Select candidate base or native config', MACOS)['run']


@pytest.mark.parametrize('code', [0, 1, 2])
def test_the_command_decides_a_macos_shape_under_justs_exports(tmp_path, code):
    scripts(tmp_path)
    (tmp_path / 'bin/just').unlink()
    (tmp_path / 'justfile').write_text('export JUST_EXPORT := "from the justfile"\n\ntest:\n    bin/test.sh\n')
    command = fake(tmp_path / 'package/bin', 'standards', code)
    shutil.copyfile(ROOT / 'scripts/test-gate-annotate.py', tmp_path / 'test-gate-annotate.py')
    # The job's own Python, in a directory of its own so the test can see it stay off PATH
    python = tmp_path / 'policy-python/bin/python3'
    python.parent.mkdir(parents=True)
    python.symlink_to(sys.executable)
    result, text = run_shell('Run Lifecycle Scripts', tmp_path, job=MACOS, MACOS_CONCERNS='', GATE_COMMAND='true',
                             STANDARDS_COMMAND=str(command), POLICY_PYTHON=str(python),
                             MANIFESTS='.proof/146.json', CALLS=str(tmp_path / 'calls'))
    assert result.returncode == code, result.stderr
    [call] = calls(tmp_path)
    assert call['args'] == ['test-gate', '--manifest', '.proof/146.json']
    assert call['STANDARDS_PYTHON'] == str(python)
    assert call['JUST_EXPORT'] == 'from the justfile'
    assert str(python.parent) not in call['PATH'].split(':')
    assert not (tmp_path / 'ran').exists()
    assert outputs(text) == {'concerns': ' test test-e2e', 'artifact-concerns': '-'.join(CONCERNS),
                             'package': 'true'}


@pytest.mark.parametrize('job', [LINUX, MACOS])
def test_the_new_steps_sit_between_policy_setup_and_the_concerns(job):
    steps = WORKFLOW['jobs'][job]['steps']
    order = ['Check Test Gate policy', 'Find proof manifests',
             'Refuse proof manifests an opted-out Test Gate cannot check', 'Set up dependencies',
             'Find standards test-gate', 'Run Lifecycle Scripts', 'Upload Lifecycle artifacts',
             'Require JUnit evidence']
    assert [steps.index(step(name, job)) for name in order] == sorted(steps.index(step(name, job)) for name in order)
    if job == LINUX:
        candidate = steps.index(step('Select candidate base or native config', job))
        assert candidate < steps.index(step('Set up dependencies', job))
    lifecycle = step('Run Lifecycle Scripts', job)
    assert lifecycle['env']['GATE_COMMAND'] == '${{ steps.command.outputs.available }}'
    assert lifecycle['env']['MANIFESTS'] == '${{ steps.manifests.outputs.manifests }}'
    assert step('Upload Lifecycle artifacts', job)['with']['name'] == (
        "${{ github.job }}-${{ steps.lifecycle.outputs.artifact-concerns || 'none' }}")
    assert step('Require JUnit evidence', job)['if'] == (
        "${{ !cancelled() && steps.lifecycle.outcome != 'skipped' && steps.command.outputs.available != 'true' }}")
    assert step('Find proof manifests', job)['run'] == step('Find proof manifests', LINUX)['run']


def test_macos_leg_mode_keeps_todays_path_and_checks_no_manifest():
    for name in ('Find proof manifests', 'Find standards test-gate'):
        assert "env.MACOS_CONCERNS == ''" in step(name, MACOS)['if']


def test_the_package_script_comes_from_the_central_checkout_the_caller_chose():
    checkout = step('Check out central Test Gate policy reader', MACOS)
    assert checkout['with']['ref'] == "${{ inputs.qualification-central-ref || 'main' }}"
    assert 'actions/macos-tools' in checkout['with']['sparse-checkout'].splitlines()
    stage = step('Stage Test Gate policy reader', MACOS)['run']
    assert 'cp .cache/central-test-gate/actions/macos-tools/standards-package.sh "$RUNNER_TEMP/standards-package.sh"' in stage
    assert stage.index('standards-package.sh') < stage.index('rm -rf .cache/central-test-gate')


@pytest.mark.parametrize('job', [LINUX, MACOS])
def test_the_annotator_comes_from_the_central_checkout_the_caller_chose(job):
    checkout = step('Check out central Test Gate policy reader', job)
    assert checkout['with']['ref'] == "${{ inputs.qualification-central-ref || 'main' }}"
    assert 'scripts/test-gate-annotate.py' in checkout['with']['sparse-checkout'].splitlines()
    stage = step('Stage Test Gate policy reader', job)['run']
    assert 'cp .cache/central-test-gate/scripts/test-gate-annotate.py "$RUNNER_TEMP/test-gate-annotate.py"' in stage
    assert stage.index('test-gate-annotate.py') < stage.index('rm -rf .cache/central-test-gate')
    assert 'bash "$GITHUB_ACTION_PATH/standards-package.sh"' in (ROOT / 'actions/macos-tools/provision.sh').read_text()

