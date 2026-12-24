import json
import os
from pathlib import Path
import subprocess

import pytest

PATH = Path(__file__).resolve().parents[1] / '.github/workflows/cancel-orphaned-runs.yml'


@pytest.fixture(scope='module')
def job():
    workflow = json.loads(subprocess.check_output(['yq', '-o=json', str(PATH)]))
    assert set(workflow['on']) == {'workflow_call'}
    cancel = workflow['jobs']['cancel']
    assert cancel['permissions'] == {'actions': 'write', 'pull-requests': 'read'}
    assert '.small' in cancel['runs-on']
    assert "github.event_name == 'delete'" in cancel['if']
    assert "github.event.ref_type == 'branch'" in cancel['if']
    return cancel


HARNESS = """
const assert = require('node:assert/strict');
const input = JSON.parse(require('node:fs').readFileSync(0));
const context = {repo: {owner: 'org', repo: 'project'}, payload: {
  ref: 'topic', repository: {id: 1, default_branch: 'main'}
}};
const core = {info() {}};
const pr = {number: 7, head: {repo: {id: 1}, ref: 'topic', sha: 'a'.repeat(40)},
  state: 'closed', created_at: '2026-01-01T00:00:00Z', closed_at: '2026-01-03T00:00:00Z', merged_at: null, ...input.pr};
const run = {id: 8, event: 'pull_request', head_branch: 'topic', head_sha: pr.head.sha,
  head_repository: {id: 1}, repository: {id: 1}, created_at: '2026-01-02T00:00:00Z',
  status: 'queued', run_attempt: 1, pull_requests: [], path: '.github/workflows/test-gate.yml',
  workflow_id: 10, workflow_url: 'https://api.github.com/repos/org/project/actions/required_workflows/10',
  ...input.run};
const cancelled = [];
const actions = {
  listWorkflowRunsForRepo: 'runs',
  async getWorkflowRun() {return {data: {...run, ...input.refresh}}},
  async cancelWorkflowRun({run_id}) {
    if (input.error === 'cancel') throw Error('denied');
    cancelled.push(run_id);
    return {status: 202};
  },
};
const pulls = {list: 'pulls', async get() {return {data: {...pr, ...input.live}}}};
const github = {rest: {actions, pulls}, async paginate(method, params) {
  if (input.error === method) throw Error('denied');
  if (method === 'runs') {
    assert.equal(params.event, 'pull_request');
    assert.equal(params.branch, 'topic');
    return params.status === run.status ? [run] : [];
  }
  assert.equal(method, 'pulls');
  if (params.state === 'open') return input.open || [];
  assert.equal(params.head, 'org:topic');
  return input.ambiguous ? [pr, {...pr, number: 9}] : [pr];
}};
(async () => {
%s
})().then(() => console.log(JSON.stringify(cancelled)));
"""


def sweep(job, workflows='image.yml', **kwargs):
    script = job['steps'][0]['with']['script']
    return subprocess.run(['node', '-e', HARNESS % script], input=json.dumps(kwargs),
                          text=True, capture_output=True,
                          env={'GITHUB_API_URL': 'https://api.github.com', 'VALIDATION_WORKFLOWS': workflows,
                               'PATH': os.environ['PATH']})


@pytest.mark.parametrize('run', [
    {}, {'status': 'in_progress', 'pull_requests': [{'number': 7}]},
    {'path': '.github/workflows/image.yml', 'workflow_url': 'https://api.github.com/repos/org/project/actions/workflows/10'},
])
def test_closed_pr_with_unique_history_even_after_deletion(job, run):
    result = sweep(job, run=run)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == [8]


@pytest.mark.parametrize('case', [
    *[{'run': {'event': event}} for event in ('push', 'release', 'workflow_dispatch', 'merge_group', 'pull_request_target')],
    {'run': {'head_repository': {'id': 2}}}, {'run': {'head_sha': 'b' * 40}},
    {'run': {'path': '.github/workflows/publish.yml'}},
    {'run': {'pull_requests': [{'number': 9}]}}, {'ambiguous': True},
    {'run': {'created_at': '2026-01-04T00:00:00Z'}},
    {'live': {'state': 'open'}}, {'refresh': {'status': 'completed'}},
    {'refresh': {'run_attempt': 2}}, {'refresh': {'event': 'push'}},
    {'refresh': {'head_sha': 'c' * 40}}, {'refresh': {'head_branch': 'other'}},
    {'open': [{'head': {'sha': 'a' * 40, 'ref': 'other'}, 'base': {'ref': 'main'}}]},
    {'open': [{'head': {'sha': 'c' * 40, 'ref': 'topic'}, 'base': {'ref': 'main'}}]},
    {'open': [{'head': {'sha': 'c' * 40, 'ref': 'other'}, 'base': {'ref': 'topic'}}]},
])
def test_skip_unsafe_or_changed_run(job, case):
    result = sweep(job, **case)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == []


MERGED = {'merged_at': '2026-01-03T00:00:00Z'}


def local(name):
    return {'path': f'.github/workflows/{name}',
            'workflow_url': 'https://api.github.com/repos/org/project/actions/workflows/10'}


@pytest.mark.parametrize(('run', 'expected'), [
    ({}, []), ({'path': '.github/workflows/standards.yml'}, []), (local('image.yml'), []),
    (local('validate.yml'), [8]), (local('release-check.yml'), [8]), (local('base-image.yml'), [8]),
])
def test_merged_pr_keeps_the_checks_of_what_landed(job, run, expected):
    names = 'image.yml, validate.yml, release-check.yml, base-image.yml'
    result = sweep(job, workflows=names, run=run, pr=MERGED)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == expected
    # Closed without a merge: nothing landed, so every one of them goes
    assert json.loads(sweep(job, workflows=names, run=run).stdout) == [8]


def test_custom_filename_requires_opt_in(job):
    run = {'path': '.github/workflows/client.tests.yaml',
           'workflow_url': 'https://api.github.com/repos/org/project/actions/workflows/10'}
    for names, expected in [('', []), ('image.yml, client.tests.yaml', [8])]:
        result = sweep(job, workflows=names, run=run)
        assert result.returncode == 0, result.stderr
        assert json.loads(result.stdout) == expected


@pytest.mark.parametrize('name', ['../foo.yml', 'a/b.yml', '*.yml', 'a.txt', 'cancel-orphaned-runs.yml'])
def test_bad_workflow_name_is_rejected(job, name):
    result = sweep(job, workflows=name)
    assert result.returncode != 0
    assert 'Invalid validation workflow' in result.stderr


@pytest.mark.parametrize('error', ['runs', 'pulls', 'cancel'])
def test_api_failure_fails_the_step(job, error):
    result = sweep(job, error=error)
    assert result.returncode != 0
    assert 'denied' in result.stderr
