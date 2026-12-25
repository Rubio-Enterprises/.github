from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PIPELINE = (ROOT / ".github/workflows/app-image-pipeline.yml").read_text()
APP_IMAGE = (ROOT / ".github/workflows/app-image.yml").read_text()
JOBS = ["changes", "build", "build-arm64", "structure-arm64", "smoke-and-test", "promote"]


def job(name: str, text: str = PIPELINE) -> str:
    """The text of one top-level job, from its key to the next job (or the end)."""
    body = text.split(f"\n  {name}:\n", 1)[1]
    return re.split(r"\n  [a-z0-9-]+:\n", body, maxsplit=1)[0]


def declared_inputs(text: str) -> list[str]:
    section = text.split("    inputs:\n", 1)[1].split("    outputs:\n", 1)[0].split("\npermissions:", 1)[0]
    return re.findall(r"^      ([a-z-]+):\n", section, flags=re.M)


class Shape(unittest.TestCase):
    def test_the_workflow_has_exactly_the_jobs_the_pipeline_chains(self):
        self.assertEqual(re.findall(r"^  ([a-z0-9-]+):\n", PIPELINE.split("\njobs:\n", 1)[1], flags=re.M), JOBS)

    def test_no_job_runs_with_more_than_it_needs_and_only_two_hold_the_oidc_token(self):
        self.assertIn("permissions: {}", PIPELINE)
        self.assertEqual(PIPELINE.count("id-token: write"), 2)
        self.assertIn("id-token: write", job("build"))
        self.assertIn("id-token: write", job("promote"))
        # Repository code runs only in the test job, and there it holds read access only
        self.assertEqual(re.search(r"permissions:\n((?:      .*\n)+)", job("smoke-and-test") + "\n").group(1), "      contents: read\n      packages: read\n")
        self.assertNotIn("packages: write", job("smoke-and-test") + job("changes") + job("structure-arm64"))
        # The arm64 build has no Build Service, so no certificate
        self.assertNotIn("id-token", job("build-arm64"))
        self.assertEqual(re.search(r"permissions:\n((?:      .*\n)+)", job("build-arm64") + "\n").group(1), "      contents: read\n      packages: write\n")

    def test_repository_tasks_run_only_in_the_read_only_test_job(self):
        for name in JOBS:
            if name != "smoke-and-test":
                self.assertNotIn("just ", job(name), name)
                self.assertNotIn("mise ", job(name), name)
                self.assertNotIn("mise-action", job(name), name)
        test = job("smoke-and-test")
        self.assertNotIn("mise-action", test)
        self.assertIn("run: just build-dev && just setup", test)
        self.assertIn('IMAGE_NAME="${IMAGE%@*}" just test-image', test)
        self.assertLess(test.index("operation: pull"), test.index("just setup"))

    def test_smoke_checks_out_only_to_mount_listed_files_and_runs_nothing_from_it(self):
        smoke = job("smoke-and-test").split("- name: Check out the caller\n", 1)[0]
        checkout = smoke.split("operation: smoke", 1)[0]
        self.assertIn("if: ${{ inputs.smoke-files != '' }}", checkout)
        self.assertIn("persist-credentials: false", checkout)
        self.assertNotIn("submodules", checkout)
        self.assertIn("SMOKE_FILES: ${{ inputs.smoke-files }}", smoke)
        self.assertNotIn("mise", smoke)
        self.assertEqual(re.findall(r"^        run: (.*)$", smoke, flags=re.M),
                         ["rm -rf .cache/central-test-gate"])
        self.assertEqual(smoke.count("run:"), 1)
        self.assertEqual(smoke.count("uses: Rubio-Enterprises/.github/actions/app-image@main"), 1)

    def test_promotion_waits_for_every_tier_and_only_a_publishing_run_promotes(self):
        promote = job("promote")
        self.assertIn("needs: [changes, build, build-arm64, structure-arm64, smoke-and-test]", promote)
        self.assertIn("inputs.publish && !cancelled() && !failure() && needs.changes.outputs.run == 'true'", promote)
        self.assertIn("uses: Rubio-Enterprises/.github/.github/workflows/app-image.yml@main", promote)
        self.assertIn("promote: true", promote)
        self.assertIn("candidate-image: ${{ needs.build.outputs.image || needs.build-arm64.outputs.image }}", promote)
        self.assertNotIn("candidate: true", promote)
        self.assertIn("needs: [changes, build, build-arm64, structure-arm64]", job("smoke-and-test"))

    def test_the_candidate_is_built_once_and_attested_only_when_it_will_be_published(self):
        build = job("build")
        self.assertIn("uses: Rubio-Enterprises/.github/.github/workflows/app-image.yml@main", build)
        self.assertIn("candidate: true", build)
        self.assertIn("attestations: ${{ inputs.publish }}", build)
        self.assertNotIn("publish:", build.replace("inputs.publish", ""))  # the build never publishes
        self.assertIn("server: ${{ inputs.smoke-command == '' }}", build)
        self.assertIn("provenance: ${{ inputs.publish && 'mode=max' || 'false' }}", job("build-arm64"))
        self.assertIn("sbom: ${{ inputs.publish }}", job("build-arm64"))

    def test_the_image_jobs_wait_for_the_change_check(self):
        for name in ("build", "build-arm64"):
            self.assertIn("needs: changes", job(name))
            self.assertIn("needs.changes.outputs.run == 'true'", job(name))
        self.assertIn("inputs.arch == 'amd64'", job("build"))
        self.assertIn("inputs.arch == 'arm64'", job("build-arm64"))
        for name in ("smoke-and-test", "promote"):
            self.assertIn("needs.changes.outputs.run == 'true'", job(name))

    def test_run_jobs_use_the_docker_route_or_the_arm_route_by_architecture(self):
        route = ("runs-on: ${{ inputs.arch == 'arm64' && (fromJSON(vars.RUNNERS || '{}').arm || fromJSON('[\"ubuntu-24.04-arm\"]')) "
                 "|| (fromJSON(vars.RUNNERS || '{}').docker || fromJSON('[\"ubuntu-latest\"]')) }}")
        self.assertIn(route, job("smoke-and-test"))
        self.assertIn("runs-on: ${{ fromJSON(vars.RUNNERS || '{}').arm || fromJSON('[\"ubuntu-24.04-arm\"]') }}", job("build-arm64"))
        for name in ("changes", "structure-arm64"):
            self.assertIn("fromJSON(vars.RUNNERS || '{}').small || fromJSON('[\"ubuntu-slim\"]')", job(name))
        self.assertNotIn("QEMU", PIPELINE.upper().replace("NO EMULATION", ""))
        self.assertNotIn("setup-qemu", PIPELINE)

    def test_heavy_build_is_off_by_default_and_reaches_only_the_amd64_build(self):
        workflow = ROOT / ".github/workflows/app-image-pipeline.yml"
        declared = json.loads(subprocess.check_output(["yq", "-o=json", str(workflow)]))["on"]["workflow_call"]["inputs"]["heavy-build"]
        self.assertEqual({key: declared[key] for key in ("type", "default")}, {"type": "boolean", "default": False})
        self.assertIn("      heavy-build: ${{ inputs.heavy-build }}\n", job("build") + "\n")
        for name in JOBS:
            if name != "build":
                self.assertNotIn("heavy-build", job(name), name)
        # The pipeline names no heavy runner itself: the builder owns that route
        self.assertNotIn("imagexl", PIPELINE.split("\njobs:\n", 1)[1])

    def test_the_arm64_structure_checks_read_the_candidate_for_its_platform(self):
        structure = job("structure-arm64")
        self.assertIn("PLATFORM: linux/arm64", structure)
        self.assertIn("REF: ${{ needs.build-arm64.outputs.image }}", structure)
        self.assertIn("operation: structure", structure)
        self.assertNotIn("mise", structure)

    def test_third_party_actions_are_pinned_and_first_party_ones_follow_main(self):
        for ref in re.findall(r"uses: (\S+)", PIPELINE):
            if ref.startswith("Rubio-Enterprises/.github/"):
                self.assertRegex(ref, r"^Rubio-Enterprises/\.github/(actions/(app-image|build-service|setup-just)|\.github/workflows/app-image\.yml)@main$")
            elif ref.startswith("./"):
                self.assertEqual(ref, "./.cache/central-test-gate/actions/prepare-hosted-docker")
            else:
                self.assertRegex(ref, r"@[a-f0-9]{40}$")

    def test_caller_text_reaches_scripts_only_through_the_environment(self):
        for run in re.findall(r"\n        run: \|\n((?:          .*\n|\n)+)", PIPELINE) + re.findall(r"\n        run: (.*)\n", PIPELINE):
            self.assertNotIn("${{", run)
        for forbidden in ("pull_request_target", "workflow_run", "secrets:", "continue-on-error", "docker/setup-qemu-action", "type=gha"):
            self.assertNotIn(forbidden, PIPELINE)

    def test_every_input_is_used_and_every_forwarded_input_exists_in_the_builder(self):
        for name in declared_inputs(PIPELINE):
            self.assertIn(f"inputs.{name}", PIPELINE.split("\njobs:\n", 1)[1], name)
        builder = declared_inputs(APP_IMAGE)
        for call in ("build", "promote"):
            section = job(call).split("    with:\n", 1)[1]
            for name in re.findall(r"^      ([a-z-]+): ", section, flags=re.M):
                self.assertIn(name, builder, f"{call} passes {name}, which app-image.yml does not declare")

    def test_the_candidate_tag_matches_the_shape_prune_deletes(self):
        # prune.sh deletes only candidate-<run>-<attempt>-<12 hex digits>; the arm64 build makes its tag in that shape
        self.assertIn("candidate-%s-%s-%s", job("build-arm64"))
        self.assertIn("od -An -N6 -tx1 /dev/urandom", job("build-arm64"))

    def test_the_arm64_image_name_is_held_to_the_repository_prefix(self):
        self.assertIn('[[ "$package" != "$repo" && "$package" != "$repo/"* ]]', job("build-arm64"))


STATUS_FUNCTION = re.compile(r"\b(?:success|failure|cancelled|always)\(\)")
TOKEN = re.compile(r"'(?:[^']|'')*'|&&|\|\||!=|!|[A-Za-z_][\w-]*(?:\.(?:[\w-]+|\*))*")


def evaluate(expression: str, contexts: dict, state: str = "success"):
    """A GitHub expression, for the operators and functions the image test jobs use. `state` is what its status functions see."""
    def read(path):
        values = [contexts]
        for key in path.split("."):
            values = [item for value in values for item in value.values()] if key == "*" else [
                value.get(key, "") if isinstance(value, dict) else "" for value in values]
        return values if "*" in path else values[0]

    def python(match):
        token = match[0]
        if token[0] == "'":
            return repr(token[1:-1].replace("''", "'"))
        if token in ("&&", "||", "!", "!="):
            return {"&&": " and ", "||": " or ", "!": " not ", "!=": "!="}[token]
        if token in ("true", "false"):
            return token.title()
        return token if expression[match.end():].startswith("(") else f"read({token!r})"

    functions = {"success": lambda: state == "success", "failure": lambda: state == "failure", "cancelled": lambda: state == "cancelled",
                 "always": lambda: True, "contains": lambda values, item: item in values, "fromJSON": json.loads}
    return eval(TOKEN.sub(python, expression).strip(), {"read": read, **functions})  # the expression is this repository's own


def holds(condition: str, contexts: dict, state: str) -> bool:
    condition = re.sub(r"^\$\{\{(.*)\}\}$", r"\1", condition.strip())
    if not STATUS_FUNCTION.search(condition):
        condition = f"success() && ({condition})"
    return bool(evaluate(condition, contexts, state))


def expand(value, contexts: dict) -> str:
    def text(match):
        found = evaluate(match[1], contexts)
        return str(found).lower() if isinstance(found, bool) else str(found)
    return re.sub(r"\$\{\{(.*?)\}\}", text, str(value))


class ImageTests(unittest.TestCase):
    """The jobs between the build and the promotion, run step by step on simulated runners. The scripts are the real ones;
    docker and just are stubs, and each job gets its own runner: an empty workspace, home, temporary folder and Docker daemon."""

    IMAGE = "ghcr.io/rubio-enterprises/example@sha256:" + "a" * 64

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.document = json.loads(subprocess.check_output(["yq", "-o=json", str(ROOT / ".github/workflows/app-image-pipeline.yml")]))
        self.jobs = self.document["jobs"]
        self.inputs = {name: value.get("default", "") for name, value in self.document["on"]["workflow_call"]["inputs"].items()}
        self.inputs["publish"] = True
        self.repository = self.root / "repository"
        (self.repository / "bin").mkdir(parents=True)
        (self.repository / "ci").mkdir()
        (self.repository / "ci/config.json").write_text("{}")
        (self.repository / "bin/test-image.sh").write_text("#!/bin/sh\n")
        (self.repository / "bin/test-image.sh").chmod(0o755)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.stub("sleep", "")
        self.stub("docker", '''echo "docker $1" >> "$EVENTS"
last="${*: -1}"
case "$1" in
  login) cat > /dev/null; mkdir -p "${DOCKER_CONFIG:-$HOME/.docker}"; echo auth > "${DOCKER_CONFIG:-$HOME/.docker}/config.json" ;;
  pull) touch "$DAEMON/image" ;;
  run)
    [[ -e "$DAEMON/image" ]] || exit 125
    [[ "$2" == --detach ]] || exit "${COMMAND_STATUS:-0}"
    touch "$DAEMON/container-$4" "$DAEMON/volume-$4" ;;
  inspect) echo "running ${HEALTH:-healthy}" ;;
  top) printf 'PID UID\\n42 1000\\n' ;;
  rm)
    [[ -z "${REMOVE_FAILS:-}" ]] || exit 1
    rm -f "$DAEMON/container-$last"
    if [[ "$*" == *--volumes* ]]; then rm -f "$DAEMON/volume-$last"; fi ;;
esac
''')
        self.stub("just", '''echo "just $*" >> "$EVENTS"
if [[ ! -e "$SEEN" ]]; then
  (cd "$DAEMON" && find . -type f; cd "$RUNNER_TEMP" && find . -mindepth 1; env | grep -o '^[A-Z_]*TOKEN=' || true) > "$SEEN"
fi
[[ "$1" != "${JUST_FAILS:-}" ]]
''')

    def stub(self, name: str, body: str) -> None:
        (self.bin / name).write_text("#!/usr/bin/env bash\nset -euo pipefail\n" + body)
        (self.bin / name).chmod(0o755)

    def run_step(self, step: dict, contexts: dict, runner: Path, extra: dict) -> bool:
        env = {**{key: value for key, value in os.environ.items() if not key.endswith("_TOKEN")},
               "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}", "HOME": str(runner / "home"), "RUNNER_TEMP": str(runner / "temp"),
               "GITHUB_WORKSPACE": str(runner / "workspace"), "GITHUB_ACTOR": "octocat", "DAEMON": str(runner / "daemon"),
               "EVENTS": str(self.events), "SEEN": str(self.seen), **extra,
               **{key: expand(value, contexts) for key, value in step.get("env", {}).items()}}
        given = {key: expand(value, contexts) for key, value in step.get("with", {}).items()}
        action = step.get("uses", "")
        command = ["bash", "-eo", "pipefail", "-c", step.get("run", "")]
        if action.startswith("actions/checkout@"):
            self.record("checkout" + (" with submodules" if "submodules" in given else ""))
            shutil.rmtree(runner / "workspace")
            shutil.copytree(self.repository, runner / "workspace")
            return True
        if action.startswith("docker/login-action@"):
            command = ["bash", "-c", "docker login < /dev/null"]
        elif action.startswith("Rubio-Enterprises/.github/actions/app-image@"):
            self.record(given["operation"])
            command = ["bash", str(ROOT / "actions/app-image" / f"{given['operation']}.sh")]
        elif action:
            self.assertIn("/actions/setup-just@", action)
            return True
        result = subprocess.run(command, env=env, cwd=runner / "workspace", capture_output=True, text=True)
        self.log += result.stdout + result.stderr
        return result.returncode == 0

    def record(self, event: str) -> None:
        with self.events.open("a") as stream:
            stream.write(event + "\n")

    def run_job(self, name: str, needs: dict, ends_in: str, extra: dict) -> dict:
        """ends_in is a piece of the step during which GitHub ends the job, as it does at the job's time limit."""
        runner = self.root / f"runner-{name}"
        shutil.rmtree(runner, ignore_errors=True)
        for folder in ("workspace", "home", "temp", "daemon"):
            (runner / folder).mkdir(parents=True)
        self.runners.append(name)
        steps: dict = {}
        contexts = {"inputs": self.inputs, "needs": needs, "steps": steps, "github": {"token": "token", "actor": "octocat"},
                    "runner": {"environment": "self-hosted", "os": "Linux"}}
        state = "success"
        for step in self.jobs[name]["steps"]:
            outcome = "skipped"
            if holds(step.get("if", "success()"), contexts, state):
                if ends_in and ends_in in json.dumps(step):
                    outcome = state = "cancelled"
                else:
                    outcome = "success" if self.run_step(step, contexts, runner, extra) else "failure"
                    state = state if outcome == "success" else "failure"
            if "id" in step:
                steps[step["id"]] = {"outcome": outcome, "outputs": {}}
        return {"result": state, "outputs": {key: expand(value, contexts) for key, value in self.jobs[name].get("outputs", {}).items()}}

    def run_pipeline(self, *, build: str = "success", ends_in: str = "", cancelled: bool = False, never_started: bool = False, **extra) -> bool:
        """Runs every job between the build and the promotion, then says whether the promotion would run."""
        self.events, self.seen, self.log, self.runners = self.root / "events", self.root / "seen", "", []
        for file in (self.events, self.seen):
            file.unlink(missing_ok=True)
        self.events.touch()
        arm = self.inputs["arch"] == "arm64"
        built = {"result": build, "outputs": {"image": self.IMAGE} if build == "success" else {}}
        skipped = {"result": "skipped", "outputs": {}}
        self.results = {"changes": {"result": "success", "outputs": {"run": "true", "test-job-minutes": "60"}},
                        "build": skipped if arm else built, "build-arm64": built if arm else skipped,
                        "structure-arm64": {"result": "success", "outputs": {}} if arm else skipped}
        for name, definition in self.jobs.items():
            if name in self.results:
                continue
            needs = {need: self.results[need] for need in definition["needs"]}
            ended = {need["result"] for need in needs.values()}
            # A job that GitHub ended by itself is `cancelled` in needs, and neither failure() nor cancelled() is true for it
            state = "cancelled" if cancelled else "failure" if "failure" in ended else "success" if ended == {"success"} else "neither"
            runs = holds(definition["if"], {"inputs": self.inputs, "needs": needs}, state)
            if name == "promote":
                return runs
            if not runs:
                self.results[name] = skipped
            elif never_started:
                self.results[name] = {"result": "cancelled", "outputs": {}}
            else:
                self.results[name] = self.run_job(name, needs, ends_in, extra)
        raise AssertionError("no promote job")

    def order(self, *wanted: str) -> list[str]:
        return [event for event in self.events.read_text().splitlines() if event in wanted]

    def outcomes(self) -> dict:
        return self.results["smoke-and-test"]["outputs"]

    def test_one_runner_smokes_the_image_then_runs_the_repositorys_test_and_promotes(self):
        for arch in ("amd64", "arm64"):
            with self.subTest(arch):
                self.inputs["arch"] = arch
                self.assertTrue(self.run_pipeline(), self.log)
                self.assertEqual(len(self.runners), 1)
                self.assertEqual(self.outcomes(), {"smoke": "success", "test": "success"})
                steps = ["smoke", "checkout with submodules", "just build-dev", "just setup", "just test-image"]
                self.assertEqual(self.order(*steps), steps)
                self.assertNotIn("::error", self.log)

    def test_a_pull_request_runs_both_tests_and_promotes_nothing(self):
        self.inputs["publish"] = False
        self.assertFalse(self.run_pipeline())
        self.assertEqual(self.outcomes(), {"smoke": "success", "test": "success"})

    def test_a_failed_smoke_is_named_and_no_repository_code_follows_it(self):
        for name, smoke_command, extra in (("server", "", {"HEALTH": "unhealthy"}), ("command-line tool", "--version", {"COMMAND_STATUS": "3"})):
            with self.subTest(name):
                self.inputs["smoke-command"] = smoke_command
                self.assertFalse(self.run_pipeline(**extra))
                self.assertEqual(self.order("checkout", "checkout with submodules", "just build-dev", "just setup", "just test-image"), [])
                self.assertEqual(self.outcomes(), {"smoke": "failure", "test": "skipped"})
                self.assertEqual(self.results["smoke-and-test"]["result"], "failure")
                self.assertIn("::error title=Smoke failed::", self.log)
                self.assertNotIn("title=Test failed", self.log)

    def test_a_failed_repository_test_is_named_and_keeps_the_smoke_result(self):
        for command, outcome in (("test-image", "failure"), ("setup", "skipped"), ("build-dev", "skipped")):
            with self.subTest(command):
                self.assertFalse(self.run_pipeline(JUST_FAILS=command))
                self.assertEqual(self.outcomes(), {"smoke": "success", "test": outcome})
                self.assertEqual(self.results["smoke-and-test"]["result"], "failure")
                self.assertIn("::error title=Test failed::", self.log)
                self.assertNotIn("title=Smoke failed", self.log)

    def test_a_repository_without_its_own_image_test_still_fails_with_the_instruction(self):
        (self.repository / "bin/test-image.sh").unlink()
        self.assertFalse(self.run_pipeline())
        self.assertIn("App Images require bin/test-image.sh", self.log)
        self.assertEqual(self.outcomes(), {"smoke": "success", "test": "failure"})

    def test_a_test_that_github_ended_never_counts_as_passed(self):
        for name, how in (("time limit during smoke", {"ends_in": '"operation": "smoke"'}), ("time limit during the test", {"ends_in": "just test-image"}),
                          ("time limit during the set-up", {"ends_in": "just setup"}), ("never got a runner", {"never_started": True})):
            with self.subTest(name):
                self.assertFalse(self.run_pipeline(**how), "an image whose test did not finish would be promoted")
        self.assertFalse(self.run_pipeline(ends_in='"operation": "smoke"'))
        self.assertEqual(self.order("just build-dev"), [])

    def test_a_cancelled_run_promotes_nothing_and_starts_no_test(self):
        self.assertFalse(self.run_pipeline(cancelled=True))
        self.assertEqual(self.runners, [])

    def test_a_build_that_failed_or_that_github_ended_takes_no_test_runner(self):
        for result in ("failure", "cancelled"):
            with self.subTest(result):
                self.assertFalse(self.run_pipeline(build=result))
                self.assertEqual(self.runners, [])

    def test_promotion_needs_the_success_of_the_job_and_of_each_test(self):
        condition = self.jobs["promote"]["if"]
        def promotes(result, smoke, test):
            tests = {"result": result, "outputs": {"smoke": smoke, "test": test}}
            needs = {"changes": {"result": "success", "outputs": {"run": "true"}}, "smoke-and-test": tests}
            return holds(condition, {"inputs": self.inputs, "needs": needs}, "neither")
        self.assertTrue(promotes("success", "success", "success"))
        for other in ("failure", "cancelled", "skipped", ""):
            for case in ((other, "success", "success"), ("success", other, "success"), ("success", "success", other)):
                with self.subTest(case):
                    self.assertFalse(promotes(*case))

    def test_nothing_of_the_smoke_test_is_left_when_repository_code_starts(self):
        self.assertTrue(self.run_pipeline(), self.log)
        # Only the image is left in the daemon: no container, no volume, no registry login of the pulls, no token
        self.assertEqual(self.seen.read_text().split(), ["./image"])

    def test_a_smoke_container_that_stays_fails_smoke_before_repository_code_starts(self):
        self.assertFalse(self.run_pipeline(REMOVE_FAILS="1"))
        self.assertEqual(self.order("just build-dev"), [])
        self.assertIn("::error title=Smoke failed::", self.log)

    def test_the_caller_is_checked_out_before_smoke_only_for_the_files_it_mounts(self):
        self.assertTrue(self.run_pipeline())
        self.assertEqual(self.order("checkout", "smoke", "checkout with submodules"), ["smoke", "checkout with submodules"])
        self.inputs["smoke-files"] = "ci/config.json:/etc/app/config.json"
        self.assertTrue(self.run_pipeline(), self.log)
        self.assertEqual(self.order("checkout", "smoke", "checkout with submodules"), ["checkout", "smoke", "checkout with submodules"])

    def test_each_test_keeps_the_whole_time_limit(self):
        check, = [step for step in self.jobs["changes"]["steps"] if step.get("name") == "Check the inputs"]
        def limit(minutes):
            output = self.root / "output"
            output.write_text("")
            env = {**os.environ, "GITHUB_OUTPUT": str(output), "ARCH": "amd64", "PUBLISH": "false", "TAGS": "", "TEST_TIMEOUT": minutes}
            result = subprocess.run(["bash", "-c", check["run"]], env=env, capture_output=True, text=True)
            return result.returncode, output.read_text()
        self.assertEqual(expand(check["env"]["TEST_TIMEOUT"], {"inputs": self.inputs}), "30")
        self.assertEqual(limit("30"), (0, "test-job-minutes=60\n"))
        self.assertEqual(limit("45"), (0, "test-job-minutes=90\n"))
        for wrong in ("0", "1.5", "", "-5", "08"):
            self.assertEqual(limit(wrong), (1, ""), wrong)
        self.assertEqual(self.jobs["changes"]["outputs"]["test-job-minutes"], "${{ steps.%s.outputs.test-job-minutes }}" % check["id"])
        tests = self.jobs["smoke-and-test"]
        self.assertEqual(tests["timeout-minutes"], "${{ fromJSON(needs.changes.outputs.test-job-minutes) }}")
        limited = [step for step in tests["steps"] if step.get("timeout-minutes") == "${{ inputs.test-timeout-minutes }}"]
        self.assertEqual([step.get("with", {}).get("operation") or re.search(r"just (setup|test-image)", step["run"])[1] for step in limited],
                         ["smoke", "setup", "test-image"])


class Tags(unittest.TestCase):
    def test_every_metadata_step_turns_the_automatic_latest_tag_off(self):
        # docker/metadata-action adds latest to every semver release by default; App Images publish none
        self.assertEqual(PIPELINE.count("docker/metadata-action@"), 1)
        self.assertEqual(APP_IMAGE.count("docker/metadata-action@"), 2)
        self.assertEqual(PIPELINE.count("flavor: |\n            latest=false\n            ${{ inputs.flavor }}"), 1)
        self.assertEqual(APP_IMAGE.count("flavor: |\n            latest=false\n            ${{ inputs.flavor }}"), 2)


class Builder(unittest.TestCase):
    def test_the_promote_job_has_no_builder_certificate_or_repository_code(self):
        promote = APP_IMAGE.split("\n  promote:\n", 1)[1]
        self.assertNotIn("id-token", promote)
        self.assertEqual(re.search(r"permissions:\n((?:      .*\n)+)", promote).group(1), "      contents: read\n      packages: write\n")
        for forbidden in ("operation: connect", "operation: build", "mise", "npm ", "pnpm", "./", "BUILD_SERVICE", "docker/build-push-action"):
            self.assertNotIn(forbidden, promote)
        self.assertIn("fromJSON(vars.RUNNERS || '{}').small", promote)
        self.assertIn("operation: promote", promote)
        # the checkout, when there is one, is data for docker/metadata-action only
        self.assertIn("if: inputs.ref != '' && inputs.ref != github.ref && inputs.ref != github.sha", promote)
        self.assertEqual(promote.count("github.token"), 1)

    def test_the_builder_does_not_build_when_promoting_and_the_other_way_round(self):
        self.assertIn("if: ${{ !cancelled() && !failure() && !inputs.promote }}", APP_IMAGE)
        self.assertIn("    if: inputs.promote\n", APP_IMAGE)
        self.assertNotIn("standards-install", APP_IMAGE)

    def test_the_builders_outputs_come_from_whichever_job_ran(self):
        for output in ("digest", "image", "version"):
            self.assertIn(f"value: ${{{{ jobs.build.outputs.{output} || jobs.promote.outputs.{output} }}}}", APP_IMAGE)
        self.assertIn("value: ${{ jobs.promote.outputs.tags }}", APP_IMAGE)

    def test_promotion_requires_a_resolved_candidate_and_excludes_the_other_modes(self):
        promote = APP_IMAGE.split("\n  promote:\n", 1)[1]
        self.assertIn("promote is exclusive with candidate", promote)
        self.assertIn("promote needs the tags input", promote)
        self.assertIn("the output it reads did not resolve", promote)


if __name__ == "__main__":
    unittest.main()
