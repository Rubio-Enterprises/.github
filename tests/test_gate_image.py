from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
from urllib.parse import parse_qs, urlsplit

import pytest

from test_test_gate import ROOT, WORKFLOW

SCRIPT = ROOT / 'scripts/test-gate-image.py'
HEAD = 'a' * 40
PR = 'on:\n  pull_request:\n  workflow_call:\n'
FILTERED = 'on:\n  push:\n    branches: [main]\n  pull_request:\n    paths:\n      - docker/**\n'


def run(number, status='completed', conclusion='success', head=HEAD):
    return {'id': 1000 + number, 'run_number': number, 'status': status, 'conclusion': conclusion,
            'pull_requests': [{'number': 17}], 'head_sha': head, 'html_url': f'https://github.com/o/r/actions/runs/{1000 + number}'}


class Api:
    """Each workflow runs reply is used once; the last repeats."""

    def __init__(self, replies, state='active', status=200, limits=(), history=None):
        self.history = history
        self.limits = list(limits)
        self.replies, self.state, self.status, self.requests = list(replies), state, status, []

    def __enter__(self):
        api = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                url = urlsplit(self.path)
                api.requests.append((url.path, parse_qs(url.query), self.headers['Authorization']))
                limit = api.limits.pop(0) if api.limits else None
                if limit:
                    code, body = limit, {'message': 'API rate limit exceeded'}
                elif api.status != 200:
                    body = {'message': 'Resource not accessible by integration'}
                    code = api.status
                elif url.path.endswith('/actions/runs'):
                    code = 200
                    body = api.history.pop(0) if isinstance(api.history, list) else api.history
                elif url.path.endswith('/runs'):
                    reply = api.replies.pop(0) if len(api.replies) > 1 else api.replies[0]
                    if isinstance(reply, dict):
                        code, body = 200, reply
                    else:
                        code, body = (404, {}) if reply is None else (200, {'workflow_runs': reply})
                else:
                    code, body = 200, {'state': api.state}
                data = json.dumps(body).encode()
                self.send_response(code)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *args):
        self.server.shutdown()

    @property
    def url(self):
        return f'http://127.0.0.1:{self.server.server_port}'


def repository(root, workflow=PR, policy=None, name='image.yml'):
    if workflow is not None:
        path = root / '.github/workflows' / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(workflow)
    if policy is not None:
        (root / '.github').mkdir(exist_ok=True)
        (root / '.github/standards.toml').write_text(policy)


def wait(root, api=None, minutes='5', grace='0', legacy=False, fake_clock=False, source_repo=1, action='opened'):
    env = {**os.environ, 'GH_TOKEN': 'token', 'HEAD_SHA': HEAD, 'PR_NUMBER': '17', 'GITHUB_REPOSITORY': 'o/r',
           'GITHUB_API_URL': api.url if api else 'http://127.0.0.1:9', 'IMAGE_WAIT_MINUTES': minutes,
           'IMAGE_POLL_SECONDS': '0', 'IMAGE_START_GRACE_SECONDS': grace}
    env.pop('GITHUB_EVENT_PATH', None)
    if legacy:
        del env['PR_NUMBER']
        event = root / 'event.json'
        event.write_text(json.dumps({'pull_request': {'number': 17}}))
        env['GITHUB_EVENT_PATH'] = str(event)
    if api and api.history:
        event = root / 'event.json'
        event.write_text(json.dumps({'action': action, 'repository': {'id': 1}, 'pull_request': {
            'number': 17, 'created_at': '2026-01-01T00:00:00Z', 'base': {'repo': {'id': 1}},
            'head': {'ref': 'topic', 'repo': {'id': source_repo}, 'sha': HEAD}}}))
        env.update(GITHUB_EVENT_PATH=str(event), GITHUB_RUN_ID='1010')
    command = [sys.executable]
    if fake_clock:
        env['IMAGE_POLL_SECONDS'] = '60'
        command += ['-c', """
import runpy, sys, time
from unittest.mock import patch
now = 0
def advance(seconds):
    global now
    now += seconds
with patch('time.monotonic', lambda: now), patch('time.sleep', advance):
    runpy.run_path(sys.argv[1], run_name='__main__')
"""]
    return subprocess.run([*command, str(SCRIPT)], cwd=root, env=env, capture_output=True, text=True, timeout=60)


def test_a_repository_without_an_image_workflow_passes_without_asking_the_api(tmp_path):
    repository(tmp_path, workflow=None)
    result = wait(tmp_path)
    assert result.returncode == 0, result.stdout
    assert 'no App Image pipeline to wait for' in result.stdout


def test_an_app_image_opt_out_passes_without_asking_the_api(tmp_path):
    repository(tmp_path, policy='[app-image]\noff = "publishes development environments only"\n')
    result = wait(tmp_path)
    assert result.returncode == 0, result.stdout
    assert '::notice::App Image opted out' in result.stdout


@pytest.mark.parametrize('policy', ['app-image = 1\n', '[app-image]\noff = ""\n', '[app-image]\noff = true\n', '[app-image\n'])
def test_an_invalid_policy_fails_closed(tmp_path, policy):
    repository(tmp_path, policy=policy)
    result = wait(tmp_path)
    assert result.returncode == 1
    assert '::error::invalid .github/standards.toml' in result.stdout


def test_an_image_workflow_without_a_pull_request_trigger_fails_with_the_fix(tmp_path):
    repository(tmp_path, workflow='on:\n  push:\n    tags: ["v*"]\n  workflow_call:\n')
    result = wait(tmp_path)
    assert result.returncode == 1
    assert 'does not run on pull_request' in result.stdout
    assert '[app-image] off' in result.stdout


@pytest.mark.parametrize('name', ['image.yml', 'image.yaml'])
def test_waits_for_the_newest_run_of_the_head_until_it_succeeds(tmp_path, name):
    repository(tmp_path, name=name)
    replies = [[], [run(7, 'queued', None)], [run(7, 'in_progress', None), run(3, conclusion='failure')],
               [run(7), run(3, conclusion='failure'), run(9, conclusion='failure', head='b' * 40)]]
    with Api(replies) as api:
        result = wait(tmp_path, api, grace='60')
    assert result.returncode == 0, result.stdout
    assert 'image.yml run #7 (https://github.com/o/r/actions/runs/1007) concluded success' in result.stdout
    assert result.stdout.count('is in_progress') == 1
    path, query, token = api.requests[0]
    assert path == f'/repos/o/r/actions/workflows/{name}/runs'
    assert query == {'head_sha': [HEAD], 'event': ['pull_request'], 'per_page': ['100']}
    assert token == 'Bearer token'


@pytest.mark.parametrize(('own', 'other', 'code'), [('success', 'cancelled', 0), ('failure', 'success', 1)])
def test_shared_head_uses_only_this_pr(tmp_path, own, other, code):
    repository(tmp_path)
    newer = dict(run(8, conclusion=other), pull_requests=[{'number': 18}])
    with Api([[newer, run(7, conclusion=own)]]) as api:
        result = wait(tmp_path, api)
    assert result.returncode == code, result.stdout
    assert 'image.yml run #7' in result.stdout


@pytest.mark.parametrize(('bad', 'reason'), [
    ([], 'went missing'),
    ([dict(run(8), pull_requests=[]), run(7)], 'ambiguous pull request'),
    ({'total_count': 2, 'workflow_runs': [run(7)]}, 'incomplete run list'),
])
@pytest.mark.parametrize('recovers', [True, False])
def test_grace_since_last_match_even_late_in_a_filtered_wait(tmp_path, bad, reason, recovers):
    repository(tmp_path, workflow=FILTERED)
    replies = [[run(7, 'in_progress', None)]] * 8 + [bad]
    if recovers:
        replies.append([run(7)])
    with Api(replies) as api:
        result = wait(tmp_path, api, minutes='20', grace='300', fake_clock=True)
    assert result.returncode == (0 if recovers else 1), result.stdout
    assert ('concluded success' if recovers else reason) in result.stdout
    assert len(api.requests) == (10 if recovers else 13)
    assert 'Nothing to wait for' not in result.stdout


@pytest.mark.parametrize(('conclusion', 'code'), [('success', 0), ('failure', 1)])
def test_run_keeps_its_pr_after_a_merge_clears_the_links(tmp_path, conclusion, code):
    repository(tmp_path)
    other = dict(run(8, conclusion='cancelled'), pull_requests=[{'number': 18}])
    going, done = run(7, 'in_progress', None), run(7, conclusion=conclusion)
    unlinked = [[dict(item, pull_requests=[]) for item in (other, own)] for own in (going, done)]
    with Api([[other, going]] + [unlinked[0]] * 10 + [unlinked[1]]) as api:
        result = wait(tmp_path, api, minutes='20', grace='300', fake_clock=True)
    assert result.returncode == code, result.stdout
    assert f'image.yml run #7 (https://github.com/o/r/actions/runs/1007) concluded {conclusion}' in result.stdout
    assert len(api.requests) == 12


def unlinked(number, workflow='image', **fields):
    return {**run(number), 'path': f'.github/workflows/{workflow}.yml', 'event': 'pull_request',
            'pull_requests': [], 'head_branch': 'topic', 'head_repository': {'id': 1},
            'created_at': '2026-01-02T00:00:00Z', **fields}


def history(*runs):
    return {'total_count': len(runs), 'workflow_runs': runs}


@pytest.mark.parametrize(('conclusion', 'code'), [('success', 0), ('failure', 1)])
@pytest.mark.parametrize('shared', [False, True])
def test_late_start_follows_only_the_merged_branch(tmp_path, conclusion, code, shared):
    repository(tmp_path)
    own = unlinked(7, conclusion=conclusion)
    other = [unlinked(8, head_branch='other')] if shared else []
    going = dict(own, status='queued', conclusion=None)
    with Api([[*other, going], [*other, own]], history=history(unlinked(10, 'test-gate'), own, *other)) as api:
        result = wait(tmp_path, api)
    assert result.returncode == code, result.stdout
    assert 'run #7 (https://github.com/o/r/actions/runs/1007) is queued' in result.stdout
    assert f'run #7 (https://github.com/o/r/actions/runs/1007) concluded {conclusion}' in result.stdout


@pytest.mark.parametrize('runs', [
    [unlinked(7), unlinked(8)],
    [unlinked(7, head_repository={'id': 2})],
    [unlinked(7, event='push')],
    [unlinked(7, head_branch='other')],
    [unlinked(7, created_at='2026-01-03T00:00:00Z')],
])
def test_unlinked_reuse_or_wrong_source_cannot_pass(tmp_path, runs):
    repository(tmp_path, workflow=FILTERED)
    with Api([runs], history=history(unlinked(10, 'test-gate'), *runs)) as api:
        result = wait(tmp_path, api)
    assert result.returncode == 1
    assert 'ambiguous pull request' in result.stdout


@pytest.mark.parametrize('gates', [
    [unlinked(10, 'test-gate'), unlinked(11, 'test-gate')],
    [unlinked(10, 'test-gate', pull_requests=[{'number': 17}])],
    [unlinked(11, 'test-gate')],
])
def test_reused_branch_or_open_gate_requires_a_link(tmp_path, gates):
    repository(tmp_path, workflow=FILTERED)
    with Api([[unlinked(7)]], history=history(*gates, unlinked(7))) as api:
        result = wait(tmp_path, api)
    assert result.returncode == 1
    assert 'ambiguous pull request' in result.stdout


@pytest.mark.parametrize(('first', 'later', 'code'), [(17, 18, 0), (18, 17, 1)])
def test_first_link_survives_branch_reuse(tmp_path, first, later, code):
    repository(tmp_path)
    gate = unlinked(10, 'test-gate', pull_requests=[{'number': 17}])
    going = unlinked(7, status='queued', pull_requests=[{'number': first}])
    done = unlinked(7, pull_requests=[{'number': later}])
    with Api([[going], [done]], history=history(gate, going)) as api:
        result = wait(tmp_path, api, grace='60', fake_clock=True)
    assert result.returncode == code, result.stdout


@pytest.mark.parametrize(('other', 'sha', 'code'), [(18, 'b' * 40, 0), (19, 'b' * 40, 1), (18, HEAD, 1)])
def test_retargeted_links_need_the_same_new_pr_at_a_different_head(tmp_path, other, sha, code):
    repository(tmp_path)
    gate = unlinked(10, 'test-gate', pull_requests=[{'number': 18, 'head': {'sha': sha}}])
    image = unlinked(7, pull_requests=[{'number': other, 'head': {'sha': sha}}])
    with Api([[image]], history=history(gate, image)) as api:
        result = wait(tmp_path, api)
    assert result.returncode == code, result.stdout


def test_even_a_matching_unlinked_pair_cannot_identify_a_fork(tmp_path):
    repository(tmp_path)
    gate = unlinked(10, 'test-gate', head_repository={'id': 2})
    image = unlinked(7, head_repository={'id': 2})
    with Api([[image]], history=history(gate, image)) as api:
        result = wait(tmp_path, api, source_repo=2)
    assert result.returncode == 1
    assert 'fork' in result.stdout


def test_remember_other_pr_even_when_our_image_is_present(tmp_path):
    repository(tmp_path)
    other = unlinked(8, pull_requests=[{'number': 18}])
    own = unlinked(7, pull_requests=[{'number': 17}], conclusion='failure')
    with Api([[other, dict(own, status='queued')], [dict(other, pull_requests=own['pull_requests']), own]],
             history=history(unlinked(10, 'test-gate'))) as api:
        result = wait(tmp_path, api)
    assert result.returncode == 1
    assert 'run #7' in result.stdout


def test_rerun_hours_later_uses_original_creation_times(tmp_path):
    repository(tmp_path)
    gate = unlinked(10, 'test-gate', run_attempt=2, run_started_at='2026-01-02T06:00:00Z')
    image = unlinked(7, created_at='2026-01-02T00:00:01Z')
    with Api([[image]], history=history(gate, image)) as api:
        result = wait(tmp_path, api)
    assert result.returncode == 0, result.stdout
    assert api.requests[1][0] == '/repos/o/r/actions/runs'


@pytest.mark.parametrize(('seconds', 'expected'), [(6, 1), (10, 1), (11, 0)])
def test_other_gate_can_own_the_image_even_outside_five_seconds(tmp_path, seconds, expected):
    repository(tmp_path, workflow=FILTERED)
    other = unlinked(11, 'test-gate', created_at=f'2026-01-02T00:00:{seconds:02}Z')
    image = unlinked(7, created_at='2026-01-02T00:00:05Z')
    with Api([[image]], history=history(unlinked(10, 'test-gate'), other, image)) as api:
        result = wait(tmp_path, api)
    assert result.returncode == expected, result.stdout
    if expected:
        assert 'multiple Test Gate runs' in result.stdout


@pytest.mark.parametrize('initial', [
    history(unlinked(7)),
    dict(history(unlinked(7), unlinked(10, 'test-gate')), total_count=3),
    history(unlinked(7), unlinked(10, 'test-gate', pull_requests=[{'number': 17}])),
])
@pytest.mark.parametrize('recovers', [True, False])
def test_late_wait_retries_missing_incomplete_or_still_linked_gate(tmp_path, initial, recovers):
    repository(tmp_path, workflow=FILTERED)
    pages = [initial, history(unlinked(7), unlinked(10, 'test-gate'))] if recovers else initial
    with Api([[unlinked(7)]], history=pages) as api:
        result = wait(tmp_path, api, grace='120', fake_clock=True)
    assert result.returncode == (0 if recovers else 1), result.stdout
    assert len(api.requests) == (4 if recovers else 6)
    assert 'Nothing to wait for' not in result.stdout
    if not recovers:
        assert 're-run' in result.stdout


def test_explicit_link_wins_over_an_older_unlinked_candidate(tmp_path):
    repository(tmp_path)
    own = unlinked(8, pull_requests=[{'number': 17}], conclusion='failure')
    with Api([[unlinked(7), own]], history=history(unlinked(10, 'test-gate'), unlinked(7), own)) as api:
        result = wait(tmp_path, api)
    assert result.returncode == 1
    assert 'run #8' in result.stdout
    assert len(api.requests) == 1


@pytest.mark.parametrize(('old_result', 'new_result', 'code'), [('failure', 'success', 0), ('success', 'failure', 1)])
def test_reopened_pr_waits_for_newer_image_link(tmp_path, old_result, new_result, code):
    repository(tmp_path)
    links = [{'number': 17}]
    old = unlinked(7, created_at='2026-01-01T01:00:00Z', pull_requests=links, conclusion=old_result)
    new = unlinked(8, conclusion=new_result)
    gate = unlinked(10, 'test-gate', pull_requests=links)
    with Api([[new, old], [dict(new, pull_requests=links), old]], history=history(gate, new, old)) as api:
        result = wait(tmp_path, api, action='reopened', grace='120', fake_clock=True)
    assert result.returncode == code, result.stdout
    assert 'run #8' in result.stdout
    assert len(api.requests) == 3


def test_after_close_newer_image_supersedes_remembered_run(tmp_path):
    repository(tmp_path)
    old = unlinked(7, created_at='2026-01-01T01:00:00Z', conclusion='failure')
    going = dict(old, status='queued', conclusion=None, pull_requests=[{'number': 17}])
    new = unlinked(8)
    with Api([[going], [new, old]], history=history(unlinked(10, 'test-gate'), new, old)) as api:
        result = wait(tmp_path, api, action='reopened', fake_clock=True)
    assert result.returncode == 0, result.stdout
    assert 'run #7 (https://github.com/o/r/actions/runs/1007) is queued' in result.stdout
    assert 'run #8 (https://github.com/o/r/actions/runs/1008) concluded success' in result.stdout


def test_late_wait_keeps_its_match_past_a_newer_unlinked_pr(tmp_path):
    repository(tmp_path)
    own = unlinked(7)
    later = unlinked(8, created_at='2026-01-02T01:00:00Z', conclusion='failure')
    gates = history(unlinked(10, 'test-gate'), unlinked(11, 'test-gate', created_at=later['created_at']), own, later)
    with Api([[later, dict(own, status='queued', conclusion=None)], [later, own]], history=gates) as api:
        result = wait(tmp_path, api, fake_clock=True)
    assert result.returncode == 0, result.stdout
    assert 'run #7 (https://github.com/o/r/actions/runs/1007) is queued' in result.stdout
    assert 'run #7 (https://github.com/o/r/actions/runs/1007) concluded success' in result.stdout


def test_old_success_relinked_to_new_pr_must_wait_for_new_run(tmp_path):
    repository(tmp_path)
    old = unlinked(7, pull_requests=[{'number': 17}], created_at='2025-12-31T23:59:59Z')
    new = unlinked(8, pull_requests=[{'number': 17}], conclusion='failure')
    with Api([[old], [new, old]], history=history(unlinked(10, 'test-gate'))) as api:
        result = wait(tmp_path, api, grace='60', fake_clock=True)
    assert result.returncode == 1
    assert 'run #8' in result.stdout


@pytest.mark.parametrize(('workflow', 'code', 'message'), [
    (FILTERED, 0, 'Nothing to wait for'), (PR, 1, 'GitHub created no run'),
])
@pytest.mark.parametrize('links', [[], [{'number': 17}]])
def test_image_before_pr_creation_counts_as_absent(tmp_path, workflow, code, message, links):
    repository(tmp_path, workflow=workflow)
    old = unlinked(7, pull_requests=links, created_at='2025-12-31T23:59:59Z')
    with Api([[old]], history=history(unlinked(10, 'test-gate'))) as api:
        result = wait(tmp_path, api)
    assert result.returncode == code, result.stdout
    assert message in result.stdout


@pytest.mark.parametrize('created', ['2026-01-01T00:00:00Z', '2026-01-01T01:00:00Z'])
def test_reopened_pr_keeps_runs_from_opening_second_and_before_reopen(tmp_path, created):
    repository(tmp_path)
    original = unlinked(7, pull_requests=[{'number': 17}], created_at=created)
    with Api([[original]], history=history(unlinked(10, 'test-gate'))) as api:
        result = wait(tmp_path, api, action='reopened')
    assert result.returncode == 0, result.stdout
    assert 'run #7' in result.stdout


def test_wait_for_link_before_deciding(tmp_path):
    repository(tmp_path, workflow=FILTERED)
    with Api([[dict(run(8), pull_requests=[])], [run(8)]]) as api:
        result = wait(tmp_path, api, grace='60')
    assert result.returncode == 0, result.stdout
    assert 'image.yml run #8' in result.stdout
    assert len(api.requests) == 2


@pytest.mark.parametrize('workflow', [PR, FILTERED])
def test_other_pr_cannot_satisfy_wait(tmp_path, workflow):
    repository(tmp_path, workflow=workflow)
    with Api([[dict(run(8), pull_requests=[{'number': 18}])]]) as api:
        result = wait(tmp_path, api)
    assert result.returncode == 1
    assert 'other pull requests' in result.stdout
    assert 'Nothing to wait for' not in result.stdout


def test_fork_with_no_link_fails_at_deadline(tmp_path):
    repository(tmp_path, workflow=FILTERED)
    with Api([[dict(run(8), pull_requests=[])]]) as api:
        result = wait(tmp_path, api, minutes='0', grace='60')
    assert result.returncode == 1
    assert 'fork' in result.stdout
    assert 'Nothing to wait for' not in result.stdout


@pytest.mark.parametrize('page', [{}, {'workflow_runs': [run(7)], 'total_count': 2}])
def test_incomplete_page_is_not_filtered_success(tmp_path, page):
    repository(tmp_path, workflow=FILTERED)
    with Api([page]) as api:
        result = wait(tmp_path, api)
    assert result.returncode == 1
    assert 'incomplete run list' in result.stdout


def test_old_workflow_reads_pr_identity_from_event(tmp_path):
    repository(tmp_path)
    with Api([[dict(run(8), pull_requests=[{'number': 18}]), run(7, conclusion='failure')]]) as api:
        result = wait(tmp_path, api, legacy=True)
    assert result.returncode == 1
    assert 'image.yml run #7' in result.stdout


@pytest.mark.parametrize('links', [None, [], [{}], [{'number': 17}, {'number': 18}]])
def test_ambiguous_run_cannot_pass_even_with_filters(tmp_path, links):
    repository(tmp_path, workflow=FILTERED)
    with Api([[dict(run(8), pull_requests=links), run(7)]]) as api:
        result = wait(tmp_path, api)
    assert result.returncode == 1, result.stdout
    assert 'ambiguous' in result.stdout


@pytest.mark.parametrize('conclusion', ['failure', 'cancelled', 'timed_out', 'action_required', 'startup_failure'])
def test_a_failed_run_fails_and_names_it(tmp_path, conclusion):
    repository(tmp_path)
    with Api([[run(4, conclusion=conclusion)]]) as api:
        result = wait(tmp_path, api)
    assert result.returncode == 1
    assert (f'::error::The App Image pipeline failed: image.yml run #4 '
            f'(https://github.com/o/r/actions/runs/1004) concluded {conclusion}') in result.stdout


@pytest.mark.parametrize('conclusion', ['neutral', 'skipped'])
def test_a_run_that_skipped_its_jobs_passes(tmp_path, conclusion):
    repository(tmp_path)
    with Api([[run(4, conclusion=conclusion)]]) as api:
        result = wait(tmp_path, api)
    assert result.returncode == 0, result.stdout


def test_a_run_still_going_at_the_deadline_fails_and_names_it(tmp_path):
    repository(tmp_path)
    with Api([[run(5, 'in_progress', None)]]) as api:
        result = wait(tmp_path, api, minutes='750', fake_clock=True)
    assert result.returncode == 1
    assert len(api.requests) == 346
    assert 'image.yml run #5 (https://github.com/o/r/actions/runs/1005) was still in_progress after 345 minutes' in result.stdout
    assert 're-run this Test Gate image job' in result.stdout


@pytest.mark.parametrize('reply', [[], None])
def test_no_run_behind_a_filtered_trigger_passes(tmp_path, reply):
    repository(tmp_path, workflow=FILTERED)
    with Api([reply]) as api:
        result = wait(tmp_path, api)
    assert result.returncode == 0, result.stdout
    assert '::notice::image.yml did not start for this pull request' in result.stdout
    assert 'filtered by paths' in result.stdout


def test_no_run_waits_out_the_grace_period_before_deciding(tmp_path):
    repository(tmp_path, workflow=FILTERED)
    with Api([[], [], [run(2)]]) as api:
        result = wait(tmp_path, api, grace='30')
    assert result.returncode == 0, result.stdout
    assert 'concluded success' in result.stdout


def test_no_run_behind_an_unfiltered_trigger_fails(tmp_path):
    repository(tmp_path)
    with Api([[]]) as api:
        result = wait(tmp_path, api)
    assert result.returncode == 1
    assert 'GitHub created no run for' in result.stdout


@pytest.mark.parametrize('state', ['disabled_manually', 'disabled_inactivity'])
def test_a_disabled_image_workflow_fails(tmp_path, state):
    repository(tmp_path, workflow=FILTERED)
    with Api([[]], state=state) as api:
        result = wait(tmp_path, api)
    assert result.returncode == 1
    assert f'image.yml is {state}' in result.stdout


def test_an_unreadable_trigger_still_gates_on_a_run(tmp_path):
    repository(tmp_path, workflow='name: image\njobs: {}\n')
    with Api([[run(1, conclusion='failure')]]) as api:
        result = wait(tmp_path, api)
    assert result.returncode == 1
    assert '::warning::Could not read the triggers' in result.stdout
    assert 'concluded failure' in result.stdout


@pytest.mark.parametrize('status', [401, 403])
def test_a_missing_actions_grant_fails_clearly(tmp_path, status):
    repository(tmp_path)
    with Api([[]], status=status) as api:
        result = wait(tmp_path, api)
    assert result.returncode == 1
    assert 'needs actions: read' in result.stdout


@pytest.mark.parametrize('status', [403, 429])
def test_throttled_list_waits_until_recovery(tmp_path, status):
    repository(tmp_path, workflow=FILTERED)
    with Api([[run(7)]], limits=[status] * 11) as api:
        result = wait(tmp_path, api)
    assert result.returncode == 0, result.stdout
    assert 'image.yml run #7' in result.stdout


@pytest.mark.parametrize('status', [403, 429])
def test_throttled_workflow_lookup_cannot_authorize_filtered_pass(tmp_path, status):
    repository(tmp_path, workflow=FILTERED)
    with Api([[], [run(8, conclusion='failure')]], limits=[None, status]) as api:
        result = wait(tmp_path, api)
    assert result.returncode == 1
    assert 'image.yml run #8' in result.stdout
    assert 'Nothing to wait for' not in result.stdout


def test_an_unreachable_api_fails_after_ten_attempts(tmp_path):
    repository(tmp_path)
    result = wait(tmp_path, minutes='5', grace='60')
    assert result.returncode == 1
    assert result.stdout.count('::warning::Reading the image.yml runs failed') == 9
    assert 'could not read the image.yml runs' in result.stdout


@pytest.mark.parametrize(('text', 'expected'), [
    ('on: pull_request', []),
    ('on: [push, "pull_request"]', []),
    ('on: [push, workflow_call]', None),
    ('on: {pull_request: {paths: [a], types: [opened]}, push: {branches: [main]}}', ['paths', 'types']),
    ('on: {push: null, pull_request: null}', []),
    ('on:\n  - push\n  - pull_request\n', []),
    ('"on":\n  pull_request:\n  push:\n    tags: ["v*"]\n', []),
    ("'on':\n  pull_request:\n    branches-ignore: [x]  # comment\n  push:\n", ['branches-ignore']),
    ('"on":\n  pull_request: {types: [opened], branches: [main]}\n', ['branches', 'types']),
    ('name: x\n# on: pull_request\non:\n  workflow_call:\n', None),
    ('on:\n  push:\n    paths: [a]\n  pull_request:\n    paths-ignore:\n      - "*.md"\n', ['paths-ignore']),
    ('on:\n  pull_request:\n    paths:\n      - docker/**\n      - "pull_request: x"\njobs:\n  a:\n    if: x\n', ['paths']),
])
def test_reads_the_pull_request_trigger_and_its_filters(text, expected):
    namespace = {'__name__': 'gate_image'}
    exec(compile(SCRIPT.read_text(), str(SCRIPT), 'exec'), namespace)
    assert namespace['pull_request_filters'](text) == expected


def test_the_image_job_waits_after_the_legs_with_read_only_actions_access():
    job = WORKFLOW['jobs']['image']
    assert job['name'] == 'image'
    assert job['needs'] == ['test-gate-linux', 'test-gate-macos']
    condition = job['if']
    for part in ('!cancelled()', '!failure()', "github.repository != 'Rubio-Enterprises/.github'",
                 "inputs.qualification-repository == ''", "github.event_name == 'pull_request'"):
        assert part in condition
    assert job['permissions'] == {'actions': 'read', 'contents': 'read'}
    assert job['runs-on'] == "${{ fromJSON(vars.RUNNERS || '{}').small || fromJSON('[\"ubuntu-slim\"]') }}"
    checkout, central, wait_step = job['steps']
    assert checkout['with']['persist-credentials'] is False
    assert checkout['with']['sparse-checkout'].split() == [
        '.github/workflows/image.yml', '.github/workflows/image.yaml', '.github/standards.toml']
    assert central['with']['repository'] == 'Rubio-Enterprises/.github'
    assert central['with']['ref'] == "${{ inputs.qualification-central-ref || 'main' }}"
    assert central['with']['sparse-checkout'] == 'scripts/test-gate-image.py'
    assert central['with']['persist-credentials'] is False
    assert wait_step['run'] == 'python3 .cache/central-test-gate/scripts/test-gate-image.py'
    assert wait_step['env']['HEAD_SHA'] == '${{ github.event.pull_request.head.sha }}'
    assert wait_step['env']['PR_NUMBER'] == '${{ github.event.pull_request.number }}'
    # The job outlives the wait, so the script reports a run still going before the job is killed
    assert wait_step['env']['IMAGE_WAIT_MINUTES'] == 345
    assert 345 + checkout['timeout-minutes'] + central['timeout-minutes'] < job['timeout-minutes'] < 360
    assert 'IMAGE_POLL_SECONDS' not in wait_step['env']


def test_only_the_image_job_reads_actions():
    for name, job in WORKFLOW['jobs'].items():
        if name != 'image':
            assert 'actions' not in job.get('permissions', {}), name
    assert WORKFLOW['permissions'] == {'contents': 'read', 'packages': 'read'}
