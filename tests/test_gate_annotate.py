"""scripts/test-gate-annotate.py, against output the real `standards test-gate` printed."""
import json
import os
import shutil
import subprocess
import sys

from test_test_gate import ROOT

ANNOTATE = ROOT / 'scripts/test-gate-annotate.py'
FIXTURES = ROOT / 'tests/fixtures/test-gate-command'


def annotate(root, output):
    return subprocess.run([sys.executable, str(ANNOTATE)], cwd=root, input=output,
                          capture_output=True, text=True)


def test_each_concern_is_grouped_and_the_result_annotated(tmp_path):
    (tmp_path / 'reports').mkdir()
    shutil.copyfile(FIXTURES / 'test-gate.json', tmp_path / 'reports/test-gate.json')
    result = annotate(tmp_path, (FIXTURES / 'output.txt').read_text())
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        '::group::bin/test.sh',
        '== bin/test.sh',
        'running the suite',
        '::endgroup::',
        '::group::bin/typecheck.sh',
        '== bin/typecheck.sh',
        'src/a.ts(3,1): error TS2304: Cannot find name 100%.',
        '::endgroup::',
        'test-gate: package is opted out: no packaged output yet',
        'test-gate: .proof/7.json: "c01 missing" (test, criterion 1): it is missing from reports/test',
        'test-gate: bin/typecheck.sh exited 2',
        'test-gate: failed (head); details in reports/test-gate.json',
        '::notice::package is opted out: no packaged output yet',
        '::error::.proof/7.json: "c01 missing" (test, criterion 1): it is missing from reports/test',
        '::error::bin/typecheck.sh exited 2',
    ]


def test_annotation_data_cannot_end_or_forge_a_command(tmp_path):
    (tmp_path / 'reports').mkdir()
    problem = 'reports/test: "100% done\n::set-env name=X::y" (a) fails\r'
    (tmp_path / 'reports/test-gate.json').write_text(json.dumps({'concerns': [], 'problems': [problem]}))
    result = annotate(tmp_path, '')
    assert result.stdout == '::error::reports/test: "100%25 done%0A::set-env name=X::y" (a) fails%0D\n'


def test_a_run_that_could_not_check_is_an_error(tmp_path):
    output = "standards test-gate: refused manifest .proof/8.json: [Errno 2] No such file or directory: '.proof/8.json'\n"
    result = annotate(tmp_path, output)
    assert result.returncode == 0
    assert result.stdout == (
        "::error::refused manifest .proof/8.json: [Errno 2] No such file or directory: '.proof/8.json'\n")


def test_output_that_is_not_utf8_passes_through(tmp_path):
    # Strict decoding, as some locales give, must not fail the leg or break the command's pipe
    result = subprocess.run([sys.executable, str(ANNOTATE)], cwd=tmp_path, input=b'== bin/test.sh\ncaf\xe9\n',
                            capture_output=True, env={**os.environ, 'PYTHONIOENCODING': 'utf-8:strict'})
    assert result.returncode == 0, result.stderr
    assert result.stdout == b'::group::bin/test.sh\n== bin/test.sh\ncaf\xe9\n::endgroup::\n'


def test_a_concern_that_never_finishes_its_group_is_closed(tmp_path):
    result = annotate(tmp_path, '== bin/test.sh\nhalf a line')
    assert result.stdout == '::group::bin/test.sh\n== bin/test.sh\nhalf a line\n::endgroup::\n'
    assert result.returncode == 0
