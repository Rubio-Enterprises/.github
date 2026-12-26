"""Contracts for the consumer release workflow and its PR discovery boundary."""

import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

import pytest

ROOT = Path(__file__).resolve().parents[1]
TEXT = (ROOT / ".github/workflows/release-please.yml").read_text()
SMALL = "${{ fromJSON(vars.RUNNERS || '{}').small || fromJSON('[\"ubuntu-slim\"]') }}"
DOCKER = (
    "${{ fromJSON(vars.RUNNERS || '{}').docker || fromJSON('[\"ubuntu-latest\"]') }}"
)


def job(name):
    return re.search(rf"(?ms)^  {name}:\n.*?(?=^  [\w-]+:|\Z)", TEXT)[0]


def lookup_script():
    block = (
        job("release").split("      - id: pr\n", 1)[1].split("        run: |\n", 1)[1]
    )
    return (
        "\n".join(
            line[10:] for line in block.splitlines() if line.startswith("          ")
        )
        + "\n"
    )


BRANCH = 'release-please--branches--main--components--example'


def steps(name):
    return json.loads(subprocess.check_output([
        'yq', '-o=json', f'.jobs.{name}.steps', ROOT / '.github/workflows/release-please.yml'
    ]))


@pytest.fixture
def run_step(tmp_path):
    gh = tmp_path / 'gh'
    gh.write_text('''#!/bin/bash
set -eu
echo "$*" >>calls
case "$1 $2" in
  'api --include')
    [[ "$*" == *"repos/owner/repo/git/ref/heads/$BRANCH"* ]] || exit 2
    [[ -n "$STATUS" ]] || exit 1
    echo "HTTP/2.0 $STATUS Status"
    echo
    if [[ $STATUS != 200 ]]; then echo 'error 404 in body'; exit 1; fi
    if [[ "$*" == *'--jq .object.sha' ]]; then echo "$SHA"; else echo '{}'; fi ;;
  'pr view') echo "$STATE" ;;
  'repo view') echo true ;;
  'pr merge') exit 0 ;;
  *) exit 2 ;;
esac
''')
    gh.chmod(0o755)

    def run(step, **env):
        return subprocess.run(
            ['bash', '-e', '-c', step['run']], cwd=tmp_path, capture_output=True, text=True,
            env={**os.environ, 'PATH': f'{tmp_path}:{os.environ["PATH"]}',
                 'GITHUB_REPOSITORY': 'owner/repo', 'GITHUB_OUTPUT': str(tmp_path / 'output'),
                 'GH_TOKEN': 'test', 'BRANCH': BRANCH, 'SHA': 'a' * 40, **env},
        )
    return run


@pytest.mark.parametrize('status', ['200', '404', '403', '429', '500', ''])
def test_lock_probes_branch_before_checkout(tmp_path, run_step, status):
    lock = steps('lock')
    probe = next(s for s in lock if s.get('id') == 'head')
    result = run_step(probe, STATUS=status)
    output = tmp_path / 'output'
    if status == '200':
        assert result.returncode == 0, result.stderr
        assert output.read_text() == 'sha=' + 'a' * 40 + '\n'
    else:
        assert not output.exists()
        if status == '404':
            assert result.returncode == 0, result.stderr
            assert BRANCH in result.stdout and '::notice::' in result.stdout
        else:
            assert result.returncode != 0
    assert lock[lock.index(probe) + 1]['with']['ref'] == '${{ steps.head.outputs.sha }}'
    for step in lock[lock.index(probe) + 1:]:
        assert step['if'].startswith("steps.head.outputs.sha != ''")


@pytest.mark.parametrize('remote,status', [
    ('present', '200'), ('deleted', '404'), ('deleted', '403'), ('reused', '200'),
])
def test_lock_push_requires_the_probed_head(tmp_path, run_step, remote, status):
    def git(*args):
        return subprocess.check_output(['git', *args], cwd=tmp_path, text=True).strip()

    git('init', '-q')
    git('config', 'user.name', 'Test')
    git('config', 'user.email', 'test@example.org')
    git('init', '-q', '--bare', 'remote.git')
    git('remote', 'add', 'origin', 'remote.git')
    (tmp_path / 'justfile').write_text('build-dev:\nexec *args:\n    {{args}}\n')
    project = tmp_path / 'pyproject.toml'
    project.write_text(
        '[project]\nname="example"\nversion="1.0.0"\nrequires-python=">=3.12"\n'
    )
    subprocess.run(['uv', 'lock', '--offline'], cwd=tmp_path, check=True)
    git('add', 'uv.lock', 'pyproject.toml', 'justfile')
    git('commit', '-qm', 'base')
    base = git('rev-parse', 'HEAD')
    project.write_text(project.read_text().replace('1.0.0', '1.1.0'))
    git('commit', '-qam', 'release')
    sha = git('rev-parse', 'HEAD')
    ref = f'refs/heads/{BRANCH}'
    if remote != 'deleted':
        # An ancestor would accept a plain fast-forward push from the old run.
        git('push', '-q', 'origin', f'{base if remote == "reused" else sha}:{ref}')
    git('checkout', '-q', '--detach', sha)
    result = run_step(steps('lock')[-1], SHA=sha, STATUS=status, UV_OFFLINE='1')
    assert git('log', '-1', '--format=%s') == 'chore: refresh uv lock', result.stderr
    head = git('ls-remote', 'origin', ref)
    if remote == 'present':
        assert result.returncode == 0, result.stderr
        assert head == f'{git("rev-parse", "HEAD")}\t{ref}'
    elif remote == 'deleted':
        assert head == ''
        assert (result.returncode == 0) == (status == '404'), result.stderr
    else:
        assert result.returncode != 0
        assert head == f'{base}\t{ref}'


@pytest.mark.parametrize('state', ['OPEN', 'MERGED', 'CLOSED', ''])
def test_arm_only_merges_an_open_pr(tmp_path, run_step, state):
    result = run_step(steps('arm')[-1], PR='22', STATE=state)
    assert (result.returncode == 0) == bool(state), result.stderr
    calls = (tmp_path / 'calls').read_text()
    if state == 'OPEN':
        assert 'pr merge 22 -R owner/repo --squash --auto' in calls
    else:
        assert 'pr merge' not in calls


class ReleaseWorkflowTests(unittest.TestCase):
    def test_three_jobs_route_only_lock_to_docker(self):
        self.assertEqual(
            re.findall(r"^  ([\w-]+):$", TEXT.split("jobs:\n")[1], re.M),
            ["release", "lock", "arm"],
        )
        for name, route in [("release", SMALL), ("lock", DOCKER), ("arm", SMALL)]:
            self.assertIn(f"runs-on: {route}", job(name))
        self.assertNotIn("actions/checkout@", job("release"))
        self.assertIn("needs.release.outputs.has-lock == 'true'", job("lock"))
        self.assertIn("needs.release.outputs.number != ''", job("lock"))
        self.assertIn("needs: [release, lock]", job("arm"))
        self.assertIn("!cancelled()", job("arm"))
        self.assertIn("needs.release.result == 'success'", job("arm"))
        self.assertIn("needs.release.outputs.number != ''", job("arm"))
        self.assertIn(
            "needs.lock.result == 'success' || needs.lock.result == 'skipped'",
            job("arm"),
        )

    def test_outputs_permissions_and_pins_preserved(self):
        for output in ["release_created", "tag_name", "version", "prs_created"]:
            self.assertIn(
                f'{output}: {{ value: "${{{{ jobs.release.outputs.{output} }}}}" }}',
                TEXT,
            )
            self.assertIn(
                f"{output}: ${{{{ steps.release.outputs.{output} }}}}", job("release")
            )
        self.assertIn("permissions:\n  contents: read\n  packages: read", TEXT)
        self.assertIn(
            "googleapis/release-please-action@45996ed1f6d02564a971a2fa1b5860e934307cf7",
            TEXT,
        )
        for name in ["release", "lock", "arm"]:
            self.assertIn("- id: app-token", job(name))
        self.assertIn("permission-contents: write", job("release"))
        self.assertIn("permission-pull-requests: write", job("release"))
        self.assertIn("permission-contents: write", job("lock"))
        self.assertNotIn("permission-pull-requests:", job("lock"))
        self.assertIn("permission-contents: write", job("arm"))
        self.assertIn("permission-pull-requests: write", job("arm"))
        self.assertIn("just build-dev\n          just exec uv lock", job("lock"))
        self.assertIn("persist-credentials: false", job("lock"))
        self.assertIn(
            'gh pr merge "$PR" -R "$GITHUB_REPOSITORY" "$method" --auto', job("arm")
        )

    def lookup(self, action_pr="", responses=None, status="200", list_exit=0):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "responses").write_text(json.dumps(responses or []))
            (root / "gh").write_text("""#!/usr/bin/env python3
import json, os, pathlib, sys
root = pathlib.Path(os.environ['FIXTURE'])
with (root / 'calls').open('a') as log:
    log.write(json.dumps(sys.argv[1:]) + '\\n')
if sys.argv[1:3] == ['pr', 'list']:
    if os.environ['LIST_EXIT'] != '0':
        print('PR lookup failed', file=sys.stderr)
        sys.exit(int(os.environ['LIST_EXIT']))
    responses = json.loads((root / 'responses').read_text())
    print(json.dumps(responses.pop(0) if responses else []))
    (root / 'responses').write_text(json.dumps(responses))
else:
    status = os.environ['STATUS']
    print('HTTP/2.0 ' + status + ' Status\\n\\n{}')
    sys.exit(0 if status == '200' else 1)
""")
            (root / "sleep").write_text('#!/bin/sh\necho sleep >>"$FIXTURE/calls"\n')
            for name in ["gh", "sleep"]:
                (root / name).chmod(0o755)
            script = root / "lookup.sh"
            script.write_text(lookup_script())
            result = subprocess.run(
                ["bash", "-e", str(script)],
                env={
                    **os.environ,
                    "PATH": f"{tmp}:{os.environ['PATH']}",
                    "FIXTURE": tmp,
                    "ACTION_PR": action_pr,
                    "STATUS": status,
                    "LIST_EXIT": str(list_exit),
                    "GITHUB_REPOSITORY": "owner/repo",
                    "GITHUB_OUTPUT": str(root / "output"),
                },
                capture_output=True,
                text=True,
            )
            output = (root / "output").read_text() if (root / "output").exists() else ""
            calls = (root / "calls").read_text() if (root / "calls").exists() else ""
            return result.returncode, output, calls, result.stderr

    def test_action_pr_is_preferred_and_head_ref_is_used_for_contents(self):
        code, out, calls, err = self.lookup(
            json.dumps(
                {"number": 22, "headBranchName": "release-please--branches--main"}
            )
        )
        self.assertEqual(code, 0, err)
        self.assertIn(
            "number=22\nbranch=release-please--branches--main\nhas-lock=true\n", out
        )
        self.assertNotIn('"list"', calls)
        self.assertIn("repos/owner/repo/contents/uv.lock", calls)
        self.assertIn("ref=release-please--branches--main", calls)
        self.assertIn("ACTION_PR: ${{ steps.release.outputs.pr }}", job("release"))

    def test_unprotected_head_never_reaches_lock_or_arm(self):
        code, out, calls, _ = self.lookup(
            responses=[[{"number": 23, "headRefName": "sprite/untrusted"}]]
        )
        self.assertNotEqual(code, 0)
        self.assertEqual(out, "")
        self.assertNotIn("contents/uv.lock", calls)
        for name in ("release", "lock", "arm"):
            self.assertIn("environment: ci-release", job(name))

    def test_fallback_retries_and_missing_lock_is_not_failure(self):
        code, out, calls, err = self.lookup(
            responses=[[], [], [{"number": 23, "headRefName": "release-please--branches--main"}]],
            status="404",
        )
        self.assertEqual(code, 0, err)
        self.assertIn("number=23\nbranch=release-please--branches--main\nhas-lock=false\n", out)
        self.assertEqual(calls.count('"list"'), 3)
        self.assertEqual(calls.count("sleep"), 2)

    def test_no_pr_is_bounded_and_does_not_probe_contents(self):
        code, out, calls, err = self.lookup()
        self.assertEqual(code, 0, err)
        self.assertEqual(out, "")
        self.assertEqual(calls.count('"list"'), 3)
        self.assertNotIn("contents/uv.lock", calls)

    def test_existing_pr_fallback_does_not_sleep(self):
        code, out, calls, err = self.lookup(
            responses=[[{"number": 24, "headRefName": "release-please--branches--main"}]]
        )
        self.assertEqual(code, 0, err)
        self.assertIn("number=24\n", out)
        self.assertIn("has-lock=true\n", out)
        self.assertEqual(calls.count('"list"'), 1)
        self.assertNotIn("sleep", calls)

    def test_malformed_action_output_fails_closed(self):
        code, out, calls, err = self.lookup(action_pr="{malformed")
        self.assertNotEqual(code, 0)
        self.assertTrue(err)
        self.assertEqual(out, "")
        self.assertEqual(calls, "")

    def test_null_action_output_falls_through_to_label_lookup(self):
        code, out, calls, err = self.lookup(
            action_pr="null",
            responses=[[{"number": 25, "headRefName": "release-please--branches--main"}]],
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(out, "number=25\nbranch=release-please--branches--main\nhas-lock=true\n")
        self.assertEqual(calls.count('"list"'), 1)
        self.assertIn("contents/uv.lock", calls)
        self.assertNotIn("sleep", calls)

    def test_failing_label_lookup_fails_without_retry(self):
        code, out, calls, err = self.lookup(list_exit=17)
        self.assertEqual(code, 17)
        self.assertIn("PR lookup failed", err)
        self.assertEqual(out, "")
        self.assertEqual(calls.count('"list"'), 1)
        self.assertNotIn("sleep", calls)
        self.assertNotIn("contents/uv.lock", calls)

    def test_contents_errors_fail_closed(self):
        code, _, calls, _ = self.lookup(
            json.dumps({"number": 22, "headBranchName": BRANCH}), status="403 Forbidden\n\nerror 404 in body"
        )
        self.assertIn("contents/uv.lock", calls)
        self.assertNotEqual(code, 0)
