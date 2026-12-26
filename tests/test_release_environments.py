import json
from pathlib import Path
import re
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize('name', ['bump-brew', 'testflight'])
def test_job_that_reads_the_callers_secrets_runs_in_its_release_environment(name):
    workflow = json.loads(subprocess.check_output(
        ['yq', '-o=json', str(ROOT / f'.github/workflows/{name}.yml')], text=True))
    declared = set(workflow['on']['workflow_call']['secrets'])
    # An environment secret cannot have a hyphen, and it reaches the job only under the declared name.
    assert all(re.fullmatch(r'[A-Z][A-Z0-9_]*', secret) for secret in declared)
    readers = {key: job for key, job in workflow['jobs'].items() if 'secrets.' in json.dumps(job)}
    assert readers
    for job in readers.values():
        assert job['environment'] == 'ci-release'
        assert set(re.findall(r'secrets\.([A-Za-z0-9_-]+)', json.dumps(job))) - {'GITHUB_TOKEN'} <= declared
