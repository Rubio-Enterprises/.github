import copy
from itertools import product
import json
import os
from pathlib import Path
import re
import subprocess

import pytest

from test_checked_tree import REPO, recorded, recorded_api

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / '.github/workflows'
READ = {'contents': 'read', 'packages': 'read'}
LOOKUP = {**READ, 'actions': 'read'}
GUARD = ("github.repository != 'Rubio-Enterprises/.github' && "
         "contains(fromJSON('[\"push\",\"workflow_dispatch\"]'), github.event_name) && "
         "github.ref == format('refs/heads/{0}', github.event.repository.default_branch)")


def workflow(name):
    return json.loads(subprocess.check_output(['yq', '-o=json', str(WORKFLOWS / f'{name}.yml')]))


def test_delivery_order_visibility_and_scratch_guard():
    private = workflow('repository-image')['jobs']['verify']
    assert private['needs'] == 'build'
    assert private['if'] == GUARD + " && needs.build.result == 'success' && inputs.image-name == ''"
    assert private['uses'] == 'Rubio-Enterprises/.github/.github/workflows/default-branch-check.yml@main'
    assert private['permissions'] == LOOKUP
    public = workflow('standards-cache')['jobs']['verify']
    assert public['if'] == GUARD + ' && github.event.repository.private == false'
    assert public['uses'] == private['uses']
    assert public['permissions'] == LOOKUP
    assert 'needs' not in public
    for job in (private, public):
        assert 'secrets' not in job
        assert 'with' not in job


@pytest.mark.parametrize(('event', 'branch', 'default', 'repository'), list(product(
    ['push', 'workflow_dispatch', 'schedule', 'pull_request', 'merge_group'],
    ['main', 'master', 'throwaway'], ['main', 'master'],
    ['Rubio-Enterprises/org-ops', 'Rubio-Enterprises/.github'])))
def test_guard(event, branch, default, repository):
    private = workflow('repository-image')['jobs']['verify']['if']
    public = workflow('standards-cache')['jobs']['verify']['if']
    assert private.startswith(GUARD + ' && ')
    assert public.startswith(GUARD + ' && ')
    expression = private.replace('inputs.image-name', "inputs['image-name']")
    code = '''const github = JSON.parse(process.argv[1]);
const needs = {build: {result: 'success'}}, inputs = {'image-name': ''};
const contains = (a, b) => a.includes(b), fromJSON = JSON.parse;
const format = (s, v) => s.replace('{0}', v);
console.log(Boolean(''' + expression + '));'
    data = {'repository': repository, 'event_name': event, 'ref': f'refs/heads/{branch}',
            'event': {'repository': {'default_branch': default}}}
    result = subprocess.check_output(['node', '-e', code, json.dumps(data)], text=True)
    expected = repository != 'Rubio-Enterprises/.github' and event in ('push', 'workflow_dispatch') and branch == default
    assert result.strip() == str(expected).lower()


@pytest.mark.parametrize('caller', ['repository-image', 'standards-cache'])
def test_caller_specific_guards(caller):
    expression = workflow(caller)['jobs']['verify']['if'].replace('inputs.image-name', "inputs['image-name']")
    cases = []
    for private, build, image in product([True, False], ['success', 'failure', 'skipped', 'cancelled'], ['', 'scratch']):
        data = {'github': {'repository': 'Rubio-Enterprises/example', 'event_name': 'push',
                           'ref': 'refs/heads/master', 'event': {'repository': {'default_branch': 'master', 'private': private}}},
                'needs': {'build': {'result': build}}, 'inputs': {'image-name': image}}
        expected = build == 'success' and not image if caller == 'repository-image' else not private
        cases.append([data, expected])
    code = '''const cases = JSON.parse(process.argv[1]);
const contains = (a, b) => a.includes(b), fromJSON = JSON.parse;
const format = (s, v) => s.replace('{0}', v);
for (const [{github, needs, inputs}, expected] of cases) {
  if (Boolean(''' + expression + ''') !== expected) process.exit(1);
}'''
    subprocess.run(['node', '-e', code, json.dumps(cases)], check=True)


def test_production_test_gate_no_qualification_no_retry():
    wf = workflow('default-branch-check')
    assert set(wf['on']) == {'workflow_call'}
    assert wf['on']['workflow_call']['inputs']['central-ref']['default'] == 'main'
    assert wf['permissions'] == LOOKUP
    call = wf['jobs']['test-gate-execution']
    assert call['permissions'] == LOOKUP
    assert call['uses'] == 'Rubio-Enterprises/.github/.github/workflows/test-gate.yml@main'
    assert 'with' not in call
    assert wf['jobs']['test-gate-main']['name'] == 'test-gate-main / test-gate'
    text = json.dumps(wf)
    for absent in ('check-pr', 'BASE_SHA', 'HEAD_SHA', 'PR_TITLE', 'qualification-',
                   'continue-on-error', 'retry', 'issues:', 'pull-requests:'):
        assert absent not in text
    assert set(wf['jobs']) == {'evidence', 'warm-macos-downloads', 'route', 'standards-linux', 'standards-macos', 'standards-main', 'test-gate-execution', 'test-gate-main'}
    assert wf['jobs']['route']['with'] == {'route': 'linux'}
    assert wf['jobs']['standards-linux']['needs'] == wf['jobs']['standards-macos']['needs'] == 'route'
    assert 'if' not in wf['jobs']['standards-linux']
    assert wf['jobs']['standards-macos']['if'] == "needs.route.outputs.platform == 'macos'"


def test_nested_permissions_fit_both_starter_callers_without_inherited_secrets():
    # Existing starter grants: cache has contents/packages read; publisher additionally
    # has packages write and id-token write. Verification may use only their intersection.
    for caller in (LOOKUP,
                   {'contents': 'read', 'packages': 'write', 'id-token': 'write', 'actions': 'read'}):
        def subset(permissions, grants):
            level = {'none': 0, 'read': 1, 'write': 2}
            for scope, value in permissions.items():
                assert level[value] <= level[grants.get(scope, 'none')], (scope, permissions, grants)

        # A called workflow's own permissions are only its jobs' default: a job may ask for more,
        # up to what the caller granted (app-image-pipeline.yml's jobs do)
        def visit(name, grants):
            wf = workflow(name)
            subset(wf.get('permissions', grants), grants)
            defaults = wf.get('permissions', grants)
            for job in wf['jobs'].values():
                permissions = job.get('permissions', defaults)
                subset(permissions, grants)
                assert 'secrets' not in job
                if 'uses' in job:
                    nested = job['uses'].split('/')[-1].split('@')[0].removesuffix('.yml')
                    visit(nested, permissions)
        visit('default-branch-check', caller)
    gate = workflow('test-gate')
    assert all(not secret.get('required', False) for secret in gate['on']['workflow_call']['secrets'].values())
    for job in gate['jobs'].values():
        for step in job.get('steps', []):
            if 'secrets.' in json.dumps(step):
                assert job is gate['jobs']['qualification']
                assert "inputs.qualification-repository != ''" in job['if']
                assert 'ci-reader-reviewed' in job['environment']['name']
                assert not any(s.get('uses', '').startswith('./') for s in job['steps'])
                assert step['uses'].startswith('actions/create-github-app-token@')


def whole_tree_steps(job):
    job = copy.deepcopy(job)
    job['steps'] = [step for step in job['steps'] if step.get('id') not in ('check-pr-ci', 'check-pr-hosted')]
    job.pop('if', None)
    if job['name'] == 'standards-macos':
        job['if'] = "needs.route.outputs.platform == 'macos'"
    for key in ('BASE_SHA', 'HEAD_SHA'):
        job.get('env', {}).pop(key, None)
    for step in job['steps']:
        if step.get('id') == 'context-hosted':
            step.pop('env', None)
            step['run'] = re.sub(r'^  --arg (BASE_SHA|HEAD_SHA|PR_TITLE) .*\n', '', step['run'], flags=re.M)
    return job


@pytest.mark.parametrize('name', ['standards-linux', 'standards-macos'])
def test_standards_steps_cannot_drift_from_pr_execution(name):
    original = whole_tree_steps(workflow('standards')['jobs'][name])
    actual = workflow('default-branch-check')['jobs'][name]
    if name == 'standards-linux':
        original['permissions'] = READ
    assert actual == original
    # Includes hosted disk preparation, full history, writable checkout, trivy restore,
    # context writer, native routing and exactly the PR macOS download-cache key/path.
    assert all('secrets.' not in json.dumps(s) or 'secrets.GITHUB_TOKEN' in json.dumps(s)
               for s in actual['steps'])


def test_standards_aggregate_preserves_fail_closed_behavior():
    original = workflow('standards')['jobs']['standards']
    actual = workflow('default-branch-check')['jobs']['standards-main']
    original['name'] = 'standards-main'
    original['needs'].insert(0, 'evidence')
    assert {key: value for key, value in actual.items() if key != 'if'} == {
        key: value for key, value in original.items() if key != 'if'
    }


@pytest.mark.parametrize(('route', 'platform', 'linux', 'macos', 'passed'), [
    ('success', 'linux', 'success', 'skipped', True),
    ('success', 'macos', 'success', 'success', True),
    ('success', 'linux', 'failure', 'skipped', False),
    ('success', 'macos', 'success', 'failure', False),
    ('success', 'macos', 'success', 'skipped', False),
    ('failure', '', 'skipped', 'skipped', False),
    ('skipped', '', 'skipped', 'skipped', False),
    ('success', 'linux', 'cancelled', 'skipped', False),
])
def test_default_branch_standards_aggregate(route, platform, linux, macos, passed):
    step, = workflow('default-branch-check')['jobs']['standards-main']['steps']
    result = subprocess.run(['bash', '-euc', step['run']], capture_output=True, text=True,
                            env={**os.environ, 'ROUTE_RESULT': route, 'PLATFORM': platform,
                                 'LINUX_RESULT': linux, 'MACOS_RESULT': macos})
    assert (result.returncode == 0) == passed


@pytest.mark.parametrize('execution', ['success', 'failure', 'cancelled', 'skipped'])
def test_default_branch_test_gate_aggregate(execution):
    job = workflow('default-branch-check')['jobs']['test-gate-main']
    step, = job['steps']
    assert step['env'] == {'EXECUTION': '${{ needs.test-gate-execution.result }}'}
    assert 'if' not in step
    result = subprocess.run(['bash', '-euc', step['run']], capture_output=True, text=True,
                            env={**os.environ, 'EXECUTION': execution})
    assert (result.returncode == 0) == (execution == 'success')


REUSED_RUNS = '{"standards":"url-1","test-gate":"url-2"}'


@pytest.mark.parametrize(('evidence_result', 'runs', 'cancelled', 'execute', 'aggregate'), [
    pytest.param('success', REUSED_RUNS, False, False, False, id='reuse'),
    pytest.param('success', '{}', False, True, True, id='no-match-or-api-error'),
    pytest.param('success', '', False, True, True, id='empty-output'),
    pytest.param('failure', '', False, True, True, id='lookup-job-failed'),
    pytest.param('failure', REUSED_RUNS, False, True, True, id='lookup-job-failed-after-output'),
    pytest.param('cancelled', '', True, False, True, id='cancelled'),
    pytest.param('success', REUSED_RUNS, True, False, False, id='cancelled-after-reuse'),
])
def test_verification_gates(evidence_result, runs, cancelled, execute, aggregate):
    jobs = workflow('default-branch-check')['jobs']
    assert jobs['route']['needs'] == jobs['test-gate-execution']['needs'] == 'evidence'
    assert jobs['test-gate-main']['needs'] == ['evidence', 'test-gate-execution']
    ids = ['route', 'test-gate-execution', 'standards-main', 'test-gate-main']
    conditions = [jobs[job]['if'].removeprefix('${{').removesuffix('}}') for job in ids]
    code = '''const [result, runs, stopped] = JSON.parse(process.argv[1]);
const needs = {evidence: {result, outputs: {runs}}};
const cancelled = () => stopped, always = () => true;
console.log(JSON.stringify([''' + ', '.join(conditions) + ']));'
    actual = subprocess.check_output(['node', '-e', code, json.dumps([evidence_result, runs, cancelled])])
    assert json.loads(actual) == [execute, execute, aggregate, aggregate]


@pytest.mark.parametrize('lookup', ['match', 'api-error', 'module-error', 'summary-error'])
def test_evidence_job_writes_both_reuse_links_before_publishing_output(tmp_path, lookup):
    job = workflow('default-branch-check')['jobs']['evidence']
    step, = [step for step in job['steps'] if step.get('id') == 'lookup']
    assert job['outputs']['runs'] == '${{ steps.lookup.outputs.runs }}'
    env, calls = recorded_api(tmp_path, recorded(), status=403 if lookup == 'api-error' else 200)
    summary = tmp_path / 'summary.md'
    output = tmp_path / 'output'
    if lookup == 'summary-error':
        summary.mkdir()
    result = subprocess.run(['bash', '-e', '-o', 'pipefail', '-c', step['run']],
                            cwd=tmp_path if lookup == 'module-error' else ROOT,
                            env={**env, 'GITHUB_STEP_SUMMARY': str(summary), 'GITHUB_OUTPUT': str(output)},
                            capture_output=True, text=True)
    if lookup == 'summary-error':
        assert result.returncode != 0
        assert not output.exists()
        return
    assert result.returncode == 0, result.stderr
    if lookup == 'module-error':
        assert '::warning::scripts/checked-tree.py exited with status 2; running verification.' in result.stdout
    else:
        assert '::warning::' not in result.stdout
    if lookup == 'match':
        expected = {'standards': f'https://github.com/{REPO}/actions/runs/43209031402',
                    'test-gate': f'https://github.com/{REPO}/actions/runs/43209031545'}
        assert summary.read_text().splitlines() == [
            f'Reused [{name}]({url}): these exact files passed.' for name, url in expected.items()
        ]
        assert json.loads(output.read_text().removeprefix('runs=')) == expected
    else:
        assert output.read_text() == 'runs={}\n'
        assert not summary.exists()
        assert calls.exists() == (lookup == 'api-error')


def test_lookup_job_and_execution_permissions_are_explicit():
    jobs = workflow('default-branch-check')['jobs']
    assert jobs['evidence']['permissions'] == {'actions': 'read', 'contents': 'read'}
    assert jobs['standards-linux']['permissions'] == READ
    assert jobs['standards-macos']['permissions'] == READ
    assert jobs['standards-main']['permissions'] == jobs['test-gate-main']['permissions'] == {}
    assert 'gh api' not in json.dumps(jobs['test-gate-main'])


def test_hosted_context_runs_without_any_pr_metadata(tmp_path):
    steps = workflow('default-branch-check')['jobs']['standards-linux']['steps']
    writer = next(step for step in steps if step.get('id') == 'context-hosted')
    subprocess.run(['git', 'init', '-q', str(tmp_path)], check=True)
    event = tmp_path / 'event.json'
    event.write_text('{"ref":"refs/heads/main"}')
    env = {**os.environ, 'GITHUB_WORKSPACE': str(tmp_path), 'GITHUB_EVENT_PATH': str(event),
           'GITHUB_WORKFLOW': 'standards', 'GITHUB_EVENT_NAME': 'push',
           'GITHUB_REPOSITORY': 'Rubio-Enterprises/example', 'GITHUB_RUN_ID': '123',
           'GITHUB_SERVER_URL': 'https://github.com', 'GITHUB_STEP_SUMMARY': '/not/mounted',
           'CI': 'true', 'TRIVY_CACHE_DIR': str(tmp_path / '.cache/trivy'),
           'XDG_CACHE_HOME': str(tmp_path / '.cache')}
    for key in ('BASE_SHA', 'HEAD_SHA', 'PR_TITLE', 'TRIVY_SKIP_DB_UPDATE'):
        env.pop(key, None)
    result = subprocess.run(['bash', '-euc', writer['run']], cwd=tmp_path, env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    context = json.loads((tmp_path / '.cache/ci/context.json').read_text())
    assert context['GITHUB_EVENT_NAME'] == 'push'
    assert context['GITHUB_EVENT_PATH'] == str(tmp_path / '.cache/ci/event.json')
    assert context['TRIVY_CACHE_DIR'] == env['TRIVY_CACHE_DIR']
    assert not {'BASE_SHA', 'HEAD_SHA', 'PR_TITLE'} & context.keys()
