"""The two required checks of this repository: `validate` and `bootstrap-test-gate`."""

from collections import Counter
from itertools import product
import json
import os
from pathlib import Path
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / '.github/workflows'
REQUIRED = ('validate', 'bootstrap-test-gate')


def load(path):
    return json.loads(subprocess.check_output(['yq', '-o=json', str(path)], text=True))


BOOTSTRAP = load(WORKFLOWS / 'bootstrap-test-gate.yml')
AGGREGATE = BOOTSTRAP['jobs']['aggregate']


def pull_request_check_names():
    """Check names this repository's own pull requests report, reusable callers excluded."""
    names = Counter()
    for path in sorted(WORKFLOWS.glob('*.yml')):
        workflow = load(path)
        triggers = workflow.get('on') or {}
        if 'pull_request' not in (triggers if isinstance(triggers, (dict, list)) else [triggers]):
            continue
        for job_id, job in workflow['jobs'].items():
            if 'uses' not in job:
                names[job.get('name', job_id)] += 1
    return names


def test_required_checks_are_unique_among_pull_request_checks():
    names = pull_request_check_names()
    # The injected workflows' own skipped runs here are what made `test-gate` ambiguous
    assert names['test-gate'] >= 1
    for name in REQUIRED:
        assert names[name] == 1, name


def test_required_checks_run_on_every_pull_request():
    validation = load(WORKFLOWS / 'workflow-validation.yml')
    assert validation['on'] == {'pull_request': None}
    assert 'if' not in validation['jobs']['validate']
    assert 'just build-dev && just check' in validation['jobs']['validate']['steps'][-1]['run']
    assert BOOTSTRAP['on'] == {'pull_request': None, 'merge_group': None}
    assert AGGREGATE['name'] == 'bootstrap-test-gate'
    assert AGGREGATE['if'] == '${{ always() }}'
    assert AGGREGATE['needs'] == ['dependency-review', 'canonical-tests']


def test_review_is_expected_exactly_where_it_runs():
    condition = BOOTSTRAP['jobs']['dependency-review']['if']
    assert AGGREGATE['env']['REVIEW_EXPECTED'] == '${{ ' + condition + ' }}'


def decide(review_expected, review, tests, tests_ran):
    needs = {'dependency-review': {'result': review, 'outputs': {}},
             'canonical-tests': {'result': tests, 'outputs': {'tests_ran': tests_ran} if tests_ran else {}}}
    step = AGGREGATE['steps'][0]
    return subprocess.run(['bash', '-e', '-c', step['run']], capture_output=True, text=True, env={
        **os.environ, 'NEEDS_JSON': json.dumps(needs), 'REVIEW_EXPECTED': review_expected})


RESULTS = ('success', 'failure', 'cancelled', 'skipped')


@pytest.mark.parametrize(('expected', 'review', 'tests', 'ran'),
                         list(product(('true', 'false'), RESULTS, RESULTS, ('true', ''))))
def test_aggregate_truth_table(expected, review, tests, ran):
    passed = (tests == 'success' and ran == 'true'
              and review == ('success' if expected == 'true' else 'skipped'))
    assert (decide(expected, review, tests, ran).returncode == 0) == passed
