import os
import subprocess

import pytest

from test_default_branch_check import workflow


def test_scan_runner_defaults_and_fallbacks():
    scan = workflow('secret-scan')
    runner = scan['on']['workflow_call']['inputs']['runner']
    assert runner['type'] == 'string'
    assert runner['default'] == 'small'
    job = scan['jobs']['trufflehog']
    assert ' '.join(job['runs-on'].split()) == (
        "${{ inputs.runner == 'medium' && "
        """(fromJSON(vars.RUNNERS || '{}').medium || fromJSON('["ubuntu-latest"]')) || """
        """fromJSON(vars.RUNNERS || '{}').small || fromJSON('["ubuntu-slim"]') }}"""
    )


@pytest.mark.parametrize('runner', ['small', 'medium', '', 'large', 'self-hosted'])
def test_scan_validates_runner_before_checkout(runner):
    first = workflow('secret-scan')['jobs']['trufflehog']['steps'][0]
    assert first['env']['SCAN_RUNNER'] == '${{ inputs.runner }}'
    result = subprocess.run(['bash', '-e', '-c', first['run']], env={**os.environ, 'SCAN_RUNNER': runner},
                            capture_output=True, text=True)
    if runner in ('small', 'medium'):
        assert result.returncode == 0
    else:
        assert result.returncode != 0
        assert '::error::' in result.stdout
