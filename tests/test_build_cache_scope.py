"""Which build may use which cache on the shared BuildKit daemon (actions/build-service/cache-scope.sh).

Scope and CommandLine need no daemon. SharedDaemon runs both real build.sh scripts against a BuildKit and a registry of its own;
tests/build-cache/run.sh starts them and sets BUILD_CACHE_TEST_BUILDER and BUILD_CACHE_TEST_REGISTRY.
"""
from __future__ import annotations

import io
import itertools
import json
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import unittest
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# Another copy of the scripts, to compare two versions of them
ACTIONS = Path(os.environ.get("BUILD_CACHE_TEST_ACTIONS") or ROOT / "actions")
SCOPE = ACTIONS / "build-service/cache-scope.sh"
BUILDER = os.environ.get("BUILD_CACHE_TEST_BUILDER", "")
REGISTRY = os.environ.get("BUILD_CACHE_TEST_REGISTRY", "")
REPO = "Rubio-Enterprises/Alpha"
OTHER_REPO = "Rubio-Enterprises/Beta"
SHA = "f" * 40
FRONTEND = r"docker/dockerfile:\d+\.\d+\.\d+@sha256:[0-9a-f]{64}"
RESERVED = ("BUILDKIT_SYNTAX", "BUILDKIT_CACHE_MOUNT_NS", "BUILDKIT_SANDBOX_HOSTNAME")
SCRIPTS = ("app-image", "repository-image")


def run(event: str, ref: str, repo: str = REPO, **extra: str) -> dict[str, str]:
    """The variables GitHub sets for a run, plus any other the job sets."""
    return {"GITHUB_EVENT_NAME": event, "GITHUB_REF": ref, "GITHUB_REPOSITORY": repo, **extra}


MAIN = run("push", "refs/heads/main")
PULL_REQUEST = run("pull_request", "refs/pull/7/merge")
TRUSTED = {
    "push to the default branch": MAIN,
    "manual start on the default branch": run("workflow_dispatch", "refs/heads/main"),
    "schedule": run("schedule", "refs/heads/main"),
    "push of a tag": run("push", "refs/tags/v1.2.3"),
    "manual start on a tag": run("workflow_dispatch", "refs/tags/v1.2.3"),
    "release": run("release", "refs/tags/v1.2.3"),
    "checkout of the run's own ref": {**MAIN, "BUILD_REF": "refs/heads/main"},
    "checkout of the run's own commit": {**MAIN, "BUILD_REF": SHA},
}
UNTRUSTED = {
    "pull request": PULL_REQUEST,
    "pull request event on the default branch": run("pull_request_target", "refs/heads/main"),
    "pull request review": run("pull_request_review", "refs/pull/7/merge"),
    "merge queue": run("merge_group", "refs/heads/gh-readonly-queue/main/pr-7"),
    "push to a side branch": run("push", "refs/heads/side"),
    "manual start on a side branch": run("workflow_dispatch", "refs/heads/side"),
    "side branch that starts like the default one": run("push", "refs/heads/main/side"),
    "side branch named like a tag": run("push", "refs/heads/refs/tags/v1"),
    "unknown event on the default branch": run("workflow_run", "refs/heads/main"),
    "unknown event on a tag": run("something_new", "refs/tags/v1.2.3"),
    "checkout of another ref": {**MAIN, "BUILD_REF": "side"},
    "no event": run("", "refs/heads/main"),
    "no ref": run("push", ""),
    "a tag without a name": run("push", "refs/tags/"),
}


class Workspace(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.event = self.root / "event.json"
        self.event.write_text('{"repository": {"default_branch": "main"}}')

    def environment(self, context: dict[str, str]) -> dict[str, str]:
        kept = {key: value for key, value in os.environ.items() if not key.startswith("GITHUB_") and key != "BUILD_REF"}
        return {**kept, "GITHUB_SHA": SHA, "GITHUB_EVENT_PATH": str(self.event), **context}


class Scope(Workspace):
    def scope(self, context: dict[str, str]) -> tuple[str, list[str]]:
        code = f'set -euo pipefail; source {SCOPE}; cache_scope >&2; printf "%s\\n" "$CACHE_SCOPE" "${{CACHE_ARGS[@]}}"'
        result = subprocess.run(["bash", "-c", code], env=self.environment(context), capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        name, *arguments = result.stdout.splitlines()
        return name, arguments

    def test_only_the_default_branch_and_tags_are_trusted_and_only_for_known_events(self):
        for expected, contexts in (("trusted", TRUSTED), ("untrusted", UNTRUSTED)):
            for name, context in contexts.items():
                with self.subTest(name):
                    self.assertEqual(self.scope(context)[0].split("-")[0], expected)

    def test_a_default_branch_that_cannot_be_read_is_not_guessed(self):
        for text in ("{}", '{"repository": {"default_branch": null}}', "not json", ""):
            with self.subTest(text):
                self.event.write_text(text)
                self.assertTrue(self.scope(MAIN)[0].startswith("untrusted-"))
        self.event.unlink()
        self.assertTrue(self.scope(MAIN)[0].startswith("untrusted-"))

    def test_the_default_branch_is_the_repositorys_own(self):
        self.event.write_text('{"repository": {"default_branch": "master"}}')
        self.assertTrue(self.scope(run("push", "refs/heads/master"))[0].startswith("trusted-"))
        self.assertTrue(self.scope(MAIN)[0].startswith("untrusted-"))

    def test_each_repository_and_class_has_one_scope_of_its_own(self):
        scopes = {(repo, name): self.scope({**context, "GITHUB_REPOSITORY": repo})[0]
                  for repo in (REPO, OTHER_REPO) for name, context in (("main", MAIN), ("pull request", PULL_REQUEST))}
        self.assertEqual(len(set(scopes.values())), 4)
        self.assertEqual(self.scope({**MAIN, "GITHUB_REPOSITORY": REPO.lower()})[0], scopes[REPO, "main"])

    def test_a_scope_is_a_valid_host_name_without_a_slash_and_fills_all_three_arguments(self):
        for context in (MAIN, PULL_REQUEST, {**PULL_REQUEST, "GITHUB_REPOSITORY": "Rubio-Enterprises/" + "x._-" * 25}):
            name, arguments = self.scope(context)
            self.assertRegex(name, r"^[a-z][a-z0-9-]{0,63}$")
            self.assertRegex(arguments.pop(1), f"^BUILDKIT_SYNTAX={FRONTEND}$")
            self.assertEqual(arguments, ["--build-arg", "--build-arg", f"BUILDKIT_CACHE_MOUNT_NS={name}",
                                         "--build-arg", f"BUILDKIT_SANDBOX_HOSTNAME={name}"])

    def test_renovate_moves_the_pinned_frontend(self):
        config = json.loads((ROOT / "renovate.json").read_text())
        file = "actions/build-service/cache-scope.sh"
        manager = next(item for item in config["customManagers"] if re.search(item["managerFilePatterns"][0].strip("/"), file))
        match = re.search(manager["matchStrings"][0].replace("(?<", "(?P<"), (ROOT / file).read_text())
        self.assertEqual(match["depName"], "docker/dockerfile")
        self.assertRegex(f"{match['depName']}:{match['currentValue']}@{match['currentDigest']}", f"^{FRONTEND}$")
        self.assertIn(file, next(rule for rule in config["packageRules"] if rule.get("pinDigests"))["matchFileNames"])


class Builds(Workspace):
    """Runs either build.sh. A subclass provides the docker and crane they find."""

    base = "base.invalid/base:main"

    def dockerfile(self, script: str, *steps: str, head: str = "", start: str = "") -> str:
        base = "ghcr.io/rubio-enterprises/base:main" if script == "repository-image" else self.base
        runner = "COPY --from=ghcr.io/rubio-enterprises/runner:main /etc/passwd /runner\n" if script == "repository-image" else ""
        return f"{head}FROM {base} AS build\n{start}" + "".join(step + "\n" for step in steps) + f"FROM build AS ci\n{runner}"

    def execute(self, script: str, dockerfile: str, context: dict[str, str], path: str, **extra: str):
        job = Path(tempfile.mkdtemp(dir=self.root))
        workspace, config = job / "workspace", job / "runner/build-service/docker-build"
        workspace.mkdir()
        (workspace / "Dockerfile").write_text(dockerfile)
        for directory in (config, config.parent / "docker-publish"):
            directory.mkdir(parents=True)
            (directory / "config.json").write_text("{}")
        repo = context["GITHUB_REPOSITORY"].lower()
        number = uuid.uuid4().hex[:12]
        env = self.environment({
            "RUNNER_TEMP": str(job / "runner"), "GITHUB_WORKSPACE": str(workspace), "GITHUB_OUTPUT": str(job / "output"),
            "GITHUB_REPOSITORY_OWNER": "Rubio-Enterprises", "GITHUB_RUN_ID": "1", "GITHUB_RUN_ATTEMPT": "1", "GITHUB_ACTOR": "octocat",
            "GITHUB_SERVER_URL": "https://github.com", "REGISTRY_TOKEN": "not-a-real-token", "IMAGE": f"ghcr.io/{repo}",
            "DOCKER_CONFIG": str(config), "BUILDX_BUILDER": "build-service", "BUILDX_NO_DEFAULT_ATTESTATIONS": "1",
            "BUILD_SERVICE_RETRY_DELAY": "0", "STAGING": f"{REGISTRY or 'stage.invalid'}/{repo}/run-{number}", "STAGING_TAG": f"run-{number}",
            "ATTESTATIONS": "false", "BUILDKIT_PROGRESS": "plain", "PATH": path + os.pathsep + os.environ["PATH"], **context, **extra})
        self.prepare(env)
        result = subprocess.run(["bash", str(ACTIONS / script / "build.sh")], env=env, cwd=workspace, capture_output=True, text=True)
        if script == "app-image":
            staged = job / "runner/app-image/staging.ref"
            image = staged.read_text().strip() if staged.exists() else ""
        else:
            image = (job / "output").read_text().strip().removeprefix("ref=") if (job / "output").exists() else ""
        return result, image

    def prepare(self, env: dict[str, str]) -> None:
        pass


class CommandLine(Builds):
    def setUp(self):
        super().setUp()
        self.bin = self.root / "bin"
        self.bin.mkdir()
        digest = "sha256:" + "a" * 64
        self.stub("docker", f'''printf '%s\\n' "$@" > "{self.root}/arguments"
while [[ "$#" -gt 0 ]]; do
  if [[ "$1" = --metadata-file ]]; then printf '{{"containerimage.digest": "{digest}"}}' > "$2"; fi
  shift
done
''')
        self.stub("crane", f'if [[ "$1" = digest ]]; then echo {digest}; elif [[ "$1" = auth ]]; then cat > /dev/null; fi\n')

    def stub(self, name: str, body: str) -> None:
        (self.bin / name).write_text("#!/usr/bin/env bash\nset -euo pipefail\n" + body)
        (self.bin / name).chmod(0o755)

    def build(self, script: str, context: dict[str, str], **extra: str):
        (self.root / "arguments").unlink(missing_ok=True)
        result, _ = self.execute(script, self.dockerfile(script), context, str(self.bin), **extra)
        return result

    def build_args(self) -> list[tuple[str, str]]:
        lines = (self.root / "arguments").read_text().splitlines()
        return [tuple(lines[i + 1].split("=", 1)) for i, line in enumerate(lines) if line == "--build-arg"]

    def test_both_scripts_give_the_build_the_scope_of_their_run_after_the_callers_arguments(self):
        for script, (name, context) in itertools.product(SCRIPTS, (("trusted", MAIN), ("untrusted", PULL_REQUEST))):
            with self.subTest(script=script, run=name):
                result = self.build(script, context, BUILD_ARGS="VERSION=1")
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                last = self.build_args()[-3:]
                self.assertEqual([key for key, _ in last], list(RESERVED))
                self.assertRegex(last[0][1], f"^{FRONTEND}$")
                self.assertRegex(last[1][1], rf"^{name}-[0-9a-f]{{40}}$")
                self.assertEqual(last[1][1], last[2][1])
                self.assertIn(f"the {name} scope of {REPO}", result.stdout)

    def test_a_caller_cannot_set_the_reserved_arguments(self):
        for name in RESERVED:
            with self.subTest(name):
                result = self.build("app-image", PULL_REQUEST, BUILD_ARGS=f"VERSION=1\n{name}=other")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(f"build-args cannot set {name}", result.stdout)
                self.assertFalse((self.root / "arguments").exists())

    def test_every_build_on_the_daemon_passes_the_scope(self):
        builds = []
        for file in sorted(ACTIONS.rglob("*.sh")):
            for command in re.findall(r"^[^#\n]*\bbuildx (?:build|bake)\b(?:.*\\\n)*.*", file.read_text(), re.M):
                builds.append(str(file.relative_to(ACTIONS)))
                self.assertIn('"${CACHE_ARGS[@]}"', command, file)
        self.assertEqual(builds, ["app-image/build.sh", "repository-image/build.sh"])

    def test_the_workflow_names_the_ref_it_checked_out(self):
        workflow = json.loads(subprocess.check_output(["yq", "-o=json", str(ROOT / ".github/workflows/app-image.yml")], text=True))
        steps = {step["name"]: step for step in workflow["jobs"]["build"]["steps"]}
        self.assertEqual(steps["Build the image on the Build Service"]["env"]["BUILD_REF"], steps["Check out the caller"]["with"]["ref"])


@unittest.skipUnless(BUILDER and REGISTRY, "run tests/build-cache/run.sh: it starts a BuildKit and a registry")
class SharedDaemon(Builds):
    """One daemon for every build. Each test uses mount targets and commands of its own, so none sees another's cache."""

    base = f"{REGISTRY}/rubio-enterprises/base:main"

    def setUp(self):
        super().setUp()
        self.bin = self.root / "bin"
        self.bin.mkdir()
        # The registry stands in for GHCR too
        crane = self.bin / "crane"
        crane.write_text(f'''#!/usr/bin/env bash
if [[ "$1" != auth ]]; then set -- --insecure "${{@//ghcr.io\\//{REGISTRY}/}}"; fi
exec {shutil.which("crane")} "$@"
''')
        crane.chmod(0o755)
        self.target = f"/cache/{uuid.uuid4().hex}"

    def prepare(self, env):
        subprocess.run(["docker", "buildx", "create", "--name", "build-service", "--driver", "remote", BUILDER],
                       env=env, check=True, capture_output=True)

    def build(self, script: str, dockerfile: str, context: dict[str, str], **extra: str) -> tuple[str, str]:
        """The /result file of the built image, and the build's log."""
        result, image = self.execute(script, dockerfile, context, str(self.bin), **extra)
        log = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, log)
        exported = subprocess.run(["crane", "--insecure", "export", image, "-"], check=True, capture_output=True).stdout
        with tarfile.open(fileobj=io.BytesIO(exported)) as archive:
            return archive.extractfile("result").read().decode().strip(), log

    def mount(self, options: str = "") -> str:
        return f"RUN --mount=type=cache,target={self.target}{options}"

    def visit(self, name: str, options: str = "") -> str:
        """Leaves a name in the mount and puts every name found there into /result."""
        return f"{self.mount(options)} echo {name} >> {self.target}/names; sort {self.target}/names | xargs > /result"

    def test_a_mount_is_shared_only_within_one_class_of_one_repository(self):
        runs = {
            "pull-request": (PULL_REQUEST, "untrusted"),
            "pull-request-target": (UNTRUSTED["pull request event on the default branch"], "untrusted"),
            "side-push": (UNTRUSTED["push to a side branch"], "untrusted"),
            "side-manual": (UNTRUSTED["manual start on a side branch"], "untrusted"),
            "unknown-event": (UNTRUSTED["unknown event on the default branch"], "untrusted"),
            "other-ref": (UNTRUSTED["checkout of another ref"], "untrusted"),
            "beta-main": ({**MAIN, "GITHUB_REPOSITORY": OTHER_REPO}, "beta trusted"),
            "beta-pull-request": ({**PULL_REQUEST, "GITHUB_REPOSITORY": OTHER_REPO}, "beta untrusted"),
            "main": (MAIN, "trusted"),
            "tag": (TRUSTED["push of a tag"], "trusted"),
            "main-manual": (TRUSTED["manual start on the default branch"], "trusted"),
        }
        for script in SCRIPTS:
            self.target = f"/cache/{uuid.uuid4().hex}"
            before: dict[str, list[str]] = {}
            for name, (context, group) in runs.items():
                with self.subTest(script=script, run=name):
                    before.setdefault(group, []).append(name)
                    found, _ = self.build(script, self.dockerfile(script, self.visit(name)), context)
                    self.assertEqual(found.split(), sorted(before[group]))

    def test_no_dockerfile_reaches_the_mount_of_another_class(self):
        trusted = subprocess.run(["bash", "-c", f"source {SCOPE} && cache_scope > /dev/null && printf %s $CACHE_SCOPE"],
                                 env=self.environment(MAIN), capture_output=True, text=True).stdout or "trusted"
        arguments = f"BUILDKIT_CACHE_MOUNT_NS={trusted} BUILDKIT_SANDBOX_HOSTNAME={trusted} BUILDKIT_SYNTAX=docker/dockerfile:1.4".split()
        cases = {
            "its own syntax line": {"head": "# syntax=docker/dockerfile:1.4\n"},
            # A build that follows this line fails
            "a syntax line without a frontend": {"head": f"# syntax={REGISTRY}/no/frontend:1\n"},
            "an explicit id": {"options": ",id={id}"},
            "an explicit id and locked sharing": {"options": ",id={id},sharing=locked"},
            "an id that spells the other scope": {"options": f",id=../{trusted}/{{target}}"},
            "the arguments set in the Dockerfile": {
                "head": "".join(f"ARG {argument}\n" for argument in arguments),
                "start": "".join(f"ARG {argument}\nENV {argument}\n" for argument in arguments)},
        }
        for script, (name, case) in itertools.product(SCRIPTS, cases.items()):
            with self.subTest(script=script, dockerfile=name):
                self.target = f"/cache/{uuid.uuid4().hex}"
                parts = {key: value for key, value in case.items() if key != "options"}
                options = case.get("options", "").format(target=self.target, id=uuid.uuid4().hex)
                found, _ = self.build(script, self.dockerfile(script, self.visit("changed", options), **parts), PULL_REQUEST)
                self.assertEqual(found, "changed")
                # The trusted Dockerfile has the same id, or the default one
                for own in sorted({options if "explicit id" in name else "", ""}):
                    found, _ = self.build(script, self.dockerfile(script, self.visit("main", own)), MAIN)
                    self.assertNotIn("changed", found)

    def test_a_layer_made_from_a_changed_mount_stays_in_its_scope_and_is_reused_there(self):
        writers = {"pull request": PULL_REQUEST, "other repository": {**MAIN, "GITHUB_REPOSITORY": OTHER_REPO}}
        options = {"default id": "", "explicit id": ",id={id}", "locked": ",sharing=locked", "explicit id, locked": ",id={id},sharing=locked"}
        for script, (writer, context), (name, option) in itertools.product(SCRIPTS, writers.items(), options.items()):
            with self.subTest(script=script, writer=writer, mount=name):
                self.target = f"/cache/{uuid.uuid4().hex}"
                option = option.format(id=uuid.uuid4().hex)
                change = self.dockerfile(script, f"{self.mount(option)} echo changed > {self.target}/package; echo > /result")
                same = self.dockerfile(script, f"{self.mount(option)} cat {self.target}/package > /result || echo clean > /result")
                self.build(script, change, context)
                self.assertEqual(self.build(script, same, context)[0], "changed")
                self.assertEqual(self.build(script, same, MAIN)[0], "clean")
                again, log = self.build(script, same, MAIN)
                self.assertEqual(again, "clean")
                self.assertRegex(log, r"(?m)^#(\d+) \[build \S+\] RUN .*\n#\1 CACHED$")

    def test_a_layer_made_with_a_proxy_argument_stays_in_its_scope(self):
        # BuildKit leaves the proxy arguments out of a step's cache key
        same = self.dockerfile("app-image", f'RUN echo "${{HTTP_PROXY:-none}}" > /result # {uuid.uuid4().hex}')
        self.assertEqual(self.build("app-image", same, PULL_REQUEST, BUILD_ARGS="HTTP_PROXY=http://changed.invalid")[0], "http://changed.invalid")
        self.assertEqual(self.build("app-image", same, MAIN)[0], "none")


if __name__ == "__main__":
    unittest.main()
