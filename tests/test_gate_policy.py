import os
from pathlib import Path
import re
import subprocess
import sys

import pytest

from test_test_gate import ROOT, WORKFLOW, junit, run_shell, scripts, step

READER = ROOT / 'scripts/test-gate-policy.py'


def policy(root, text):
    path = root / '.github/standards.toml'
    path.parent.mkdir(exist_ok=True)
    path.write_text(text)


def read(root, mode=None, declared='', only=''):
    output = root / 'output'
    output.write_text('')
    command = [sys.executable, str(READER)]
    if mode:
        command += ['--select', mode]
    result = subprocess.run(command, cwd=root, capture_output=True, text=True,
                            env={**os.environ, 'GITHUB_OUTPUT': str(output), 'MACOS_CONCERNS': declared,
                                 'MACOS_ONLY_CONCERNS': only})
    return result, dict(line.split('=', 1) for line in output.read_text().splitlines())


@pytest.mark.parametrize('text', [
    '[test-gate.unknown]\noff = "tracked"',
    '[test-gate]\ne2e = false',
    '[test-gate.test-e2e]',
    '[test-gate.test-e2e]\noff = ""',
    '[test-gate.test-e2e]\noff = "   "',
    '[test-gate.test-e2e]\noff = true',
    '[test-gate.test-e2e]\noff = 3',
    '[test-gate]\noff = "whole gate"\n[test-gate.test-e2e]\noff = "tracked"',
])
@pytest.mark.parametrize('mode', [None, 'linux', 'macos'])
def test_invalid_concern_policy_fails_closed(tmp_path, text, mode):
    scripts(tmp_path)
    policy(tmp_path, text)
    result, output = read(tmp_path, mode)
    assert result.returncode != 0
    assert '::error::invalid .github/standards.toml' in result.stderr
    assert output == {}


@pytest.mark.parametrize(('text', 'printed'), [
    (None, ''),
    ('[test-gate.test]\noff = "tracked"', ''),
    ('[test-gate]\noff = "documentation only"', 'documentation only'),
    ('[test-gate]\noff = """documentation\n   only """', 'documentation only'),
])
def test_opt_out_reason_prints_the_whole_gate_reason_on_one_line(tmp_path, text, printed):
    scripts(tmp_path)
    if text is not None:
        policy(tmp_path, text)
    result = subprocess.run([sys.executable, str(READER), '--opt-out-reason'], cwd=tmp_path,
                            capture_output=True, text=True, env={k: v for k, v in os.environ.items()
                                                                 if k != 'GITHUB_OUTPUT'})
    assert result.returncode == 0, result.stderr
    assert result.stdout == f'{printed}\n'


def test_opt_out_reason_fails_closed_on_an_invalid_policy(tmp_path):
    policy(tmp_path, '[test-gate]\noff = ""')
    result = subprocess.run([sys.executable, str(READER), '--opt-out-reason'], cwd=tmp_path,
                            capture_output=True, text=True)
    assert result.returncode != 0
    assert '::error::invalid .github/standards.toml' in result.stderr


@pytest.mark.parametrize('concern', ['test', 'typecheck', 'test-e2e', 'package'])
@pytest.mark.parametrize('mode', [None, 'linux', 'macos'])
def test_stale_declaration_fails_on_every_leg(tmp_path, concern, mode):
    policy(tmp_path, f'[test-gate.{concern}]\noff = "tracked"')
    result, output = read(tmp_path, mode)
    assert result.returncode != 0
    assert f'requires existing bin/{concern}.sh' in result.stderr
    assert output == {}


@pytest.mark.parametrize(('mode', 'declared', 'expected'), [
    ('linux', '', ['test', 'typecheck', 'test-e2e', 'package']),
    ('macos', '', ['test', 'typecheck', 'test-e2e', 'package']),
    ('macos', 'package test-e2e test', ['test', 'test-e2e', 'package']),
])
def test_no_declaration_preserves_selection(tmp_path, mode, declared, expected):
    scripts(tmp_path)
    result, output = read(tmp_path, mode, declared)
    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == expected
    assert output['artifact-concerns'] == '-'.join(expected)
    assert output['concerns'].split() == [c for c in expected if c in ('test', 'test-e2e')]


@pytest.mark.parametrize('concern', ['test', 'typecheck', 'test-e2e', 'package'])
@pytest.mark.parametrize(('job', 'declared'), [
    ('test-gate-linux', ''), ('test-gate-macos', ''),
    ('test-gate-macos', 'test typecheck test-e2e package'),
])
def test_concern_optout_keeps_script_but_removes_execution_evidence_and_artifact_name(tmp_path, concern, job, declared):
    scripts(tmp_path)
    policy(tmp_path, f'[test-gate.{concern}]\noff = "Tracked in https://github.com/Rubio-Enterprises/noVNC-ARD/issues/124"')
    result, output = run_shell('Run Lifecycle Scripts', tmp_path, job=job,
                               CI_IMAGE='true', MACOS_CONCERNS=declared,
                               PATH=f'{tmp_path / "bin"}:{os.environ["PATH"]}')
    assert result.returncode == 0, result.stderr
    expected = ['test', 'typecheck', 'test-e2e', 'package']
    expected = [c for c in expected if c != concern]
    assert (tmp_path / 'ran').read_text().splitlines() == expected if expected else not (tmp_path / 'ran').exists()
    assert (tmp_path / f'bin/{concern}.sh').exists()
    values = dict(line.split('=', 1) for line in output.splitlines())
    assert values['artifact-concerns'] == ('-'.join(expected) or 'none')
    assert values['concerns'].split() == [c for c in expected if c in ('test', 'test-e2e')]
    assert junit(tmp_path, concerns=values['concerns']).returncode == 0
    assert f'::notice::Test Gate concern {concern} opted out' in result.stderr
    assert 'reason recorded in .github/standards.toml' in result.stderr
    assert ('package' in values) == ('package' in expected)


@pytest.mark.parametrize(('only', 'expected'), [
    ('package', ['test', 'typecheck', 'test-e2e']),
    ('test package', ['typecheck', 'test-e2e']),
    ('test typecheck test-e2e package', []),
    ('', ['test', 'typecheck', 'test-e2e', 'package']),
])
def test_linux_leg_skips_macos_only_concerns(tmp_path, only, expected):
    scripts(tmp_path)
    result, output = read(tmp_path, 'linux', only=only)
    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == expected
    assert output['artifact-concerns'] == ('-'.join(expected) or 'none')
    assert output['concerns'].split() == [c for c in expected if c in ('test', 'test-e2e')]
    for concern in only.split():
        assert f'::notice::Test Gate concern {concern} runs only on the macOS leg' in result.stderr
    assert (tmp_path / 'bin/package.sh').exists()


@pytest.mark.parametrize('declared', ['', 'test package'])
def test_macos_leg_ignores_macos_only_concerns(tmp_path, declared):
    scripts(tmp_path)
    result, output = read(tmp_path, 'macos', declared, only='test package')
    assert result.returncode == 0, result.stderr
    expected = declared.split() or ['test', 'typecheck', 'test-e2e', 'package']
    assert result.stdout.split() == expected
    assert 'runs only on the macOS leg' not in result.stderr


def test_macos_only_combines_with_a_concern_optout(tmp_path):
    scripts(tmp_path)
    policy(tmp_path, '[test-gate.typecheck]\noff = "tracked"')
    result, output = read(tmp_path, 'linux', only='package')
    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == ['test', 'test-e2e']
    assert output['artifact-concerns'] == 'test-test-e2e'
    assert '::notice::Test Gate concern typecheck opted out' in result.stderr
    assert '::notice::Test Gate concern package runs only on the macOS leg' in result.stderr


def test_whole_optout_reports_no_macos_only_concern(tmp_path):
    scripts(tmp_path)
    policy(tmp_path, '[test-gate]\noff = "Documentation only"')
    result, output = read(tmp_path, 'linux', only='package')
    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == []
    assert output['artifact-concerns'] == 'none'
    assert 'runs only on the macOS leg' not in result.stderr


@pytest.mark.parametrize('only', ['bad', 'package e2e', 'Package'])
def test_unknown_macos_only_concern_fails_closed(tmp_path, only):
    scripts(tmp_path)
    result, output = read(tmp_path, 'linux', only=only)
    assert result.returncode != 0
    assert '::error::invalid MACOS_ONLY_CONCERNS: unknown concern' in result.stderr
    assert output == {}


def test_linux_workflow_leaves_macos_only_concern_to_the_macos_leg(tmp_path):
    scripts(tmp_path)
    linux, output = run_shell('Run Lifecycle Scripts', tmp_path, job='test-gate-linux', CI_IMAGE='true',
                              MACOS_ONLY_CONCERNS='package', PATH=f'{tmp_path / "bin"}:{os.environ["PATH"]}')
    assert linux.returncode == 0, linux.stderr
    assert (tmp_path / 'ran').read_text().splitlines() == ['test', 'typecheck', 'test-e2e']
    values = dict(line.split('=', 1) for line in output.splitlines())
    assert values['artifact-concerns'] == 'test-typecheck-test-e2e'
    assert 'package' not in values
    assert junit(tmp_path, concerns=values['concerns']).returncode == 0
    (tmp_path / 'ran').unlink()
    macos, output = run_shell('Run Lifecycle Scripts', tmp_path, job='test-gate-macos', MACOS_CONCERNS='test package',
                              MACOS_ONLY_CONCERNS='package', PATH=f'{tmp_path / "bin"}:{os.environ["PATH"]}')
    assert macos.returncode == 0, macos.stderr
    assert (tmp_path / 'ran').read_text().splitlines() == ['test', 'package']
    assert dict(line.split('=', 1) for line in output.splitlines())['package'] == 'true'


@pytest.mark.parametrize('job', ['test-gate-linux', 'test-gate-macos'])
def test_staged_policy_reader_source_is_retained(job):
    stage = step('Stage Test Gate policy reader', job)
    assert 'cp .cache/central-test-gate/scripts/test-gate-policy.py ' in stage['run']
    assert READER.is_file(), 'Retain the reader source while the workflow stages it, including on revert'


def test_macos_policy_uses_provisioned_python_for_both_reads():
    steps = WORKFLOW['jobs']['test-gate-macos']['steps']
    setup = step('Set up policy Python', 'test-gate-macos')
    assert setup['uses'].startswith('actions/setup-python@')
    # A Python 3 pin (Renovate moves it), not a range or `3.x`
    assert re.fullmatch(r'3\.\d+(\.\d+)?', setup['with']['python-version'])
    for name in ('Check Test Gate policy', 'Run Lifecycle Scripts'):
        reader = step(name, 'test-gate-macos')
        assert steps.index(setup) < steps.index(reader)
        assert reader['env']['POLICY_PYTHON'] == '${{ steps.policy-python.outputs.python-path }}'
        assert '"$POLICY_PYTHON" "$RUNNER_TEMP/test-gate-policy.py"' in reader['run']


def test_every_concern_computing_job_uses_one_reader_and_default_branch_delegates():
    for job in ('test-gate-linux', 'test-gate-macos'):
        assert 'test-gate-policy.py' in step('Check Test Gate policy', job)['run']
        lifecycle = step('Run Lifecycle Scripts', job)['run']
        assert f'test-gate-policy.py" --select {job.removeprefix("test-gate-")}' in lifecycle
        assert 'artifact_concerns=' not in lifecycle
        assert 'tomllib' not in str(WORKFLOW['jobs'][job])
        assert 'for step in test typecheck test-e2e package' not in lifecycle
        steps = WORKFLOW['jobs'][job]['steps']
        stage = step('Stage Test Gate policy reader', job)
        assert steps.index(stage) < steps.index(step('Check Test Gate policy', job))
        assert 'rm -rf .cache/central-test-gate' in stage['run']
    import json
    default = json.loads(subprocess.check_output(['yq', '-o=json', str(ROOT / '.github/workflows/default-branch-check.yml')]))
    assert default['jobs']['test-gate-execution']['uses'] == 'Rubio-Enterprises/.github/.github/workflows/test-gate.yml@main'
    assert 'concerns=' not in str(default)
