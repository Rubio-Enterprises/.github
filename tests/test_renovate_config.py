"""Behavioral contract tests for the organization Renovate preset."""

from __future__ import annotations

import json
import re
import unittest
from collections.abc import Iterator
from pathlib import Path, PurePosixPath
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
CONFIG = json.loads((ROOT / "default.json").read_text(encoding="utf-8"))

REGISTRY_FIXTURE = """\
[tools.pypi-only]
description = "A PyPI dependency that the custom manager must ignore"
version = "9.9.9"

[tools.sha-tool]
description = "A SHA-pinned first-party tool"
version = "0123456789abcdef0123456789abcdef01234567"  # v1.2.3
source = "git+ssh://git@github.com/Rubio-Enterprises/sha-tool"
personal_only = true

[tools.tag-tool]
description = "A tag-only pin that pinDigests must bootstrap"
version = "v2.3.4"
source = "git+ssh://git@github.com/Rubio-Enterprises/tag-tool"

[tools.after]
description = "A following table that no match may consume"
version = "1.0.0"
"""

AGENT_SANDBOX_DEPS = [
    "kubernetes-sigs/agent-sandbox",
    "registry.k8s.io/agent-sandbox/agent-sandbox-controller",
]
CLAUDE_CODE_DEP = "@anthropic-ai/claude-code"
# Renovate's default schedule while the temporary daily drain is on (from 2026-11-25)
DEFAULT_SCHEDULE = ["at any time"]
UNGROUPED_EXPRESSION = "$not($exists(groupName)) or groupName = null"
WAITS_FOR_PERSON_EXPRESSION = "automerge = false"
# The docker image and pin groups take only ungrouped updates that merge by themselves
UNGROUPED_AUTOMERGE_EXPRESSION = f"({UNGROUPED_EXPRESSION}) and automerge = true"
# Renovate 45.1.0's own `pin` and `pinDigest` defaults (lib/config/options/index.ts). flatten.ts
# (workers/repository/updates/flatten.ts) merges the update type's object between its two
# passes of packageRules, so its Pin Dependencies group beat every guarded group rule.
RENOVATE_UPDATE_TYPE_DEFAULTS: dict[str, dict[str, Any]] = {
    "pin": {"groupName": "Pin Dependencies", "groupSlug": "pin-dependencies"},
    "pinDigest": {"groupName": "Pin Dependencies", "groupSlug": "pin-dependencies"},
}
GROUP_IN_EXPRESSION = re.compile(r"^(?P<held>automerge = false and )?groupName in \[(?P<names>[^\]]*)\]$")
# The marker .github-private's renovate-release-age.py adds to updates it aged
RELEASE_AGE_MARKER = "<!-- renovate-release-age:"
RELEASE_AGE_EXPRESSION = f"$count(prBodyNotes[$contains($, '{RELEASE_AGE_MARKER}')]) > 0"
RELEASE_AGE_NOTE = (
    "<!-- renovate-release-age: first seen at least 7 days ago -->**Release age:** the central "
    "Renovate runner first saw this image tag at least 7 days ago, so the update may merge by "
    "itself once its checks pass."
)
RELEASE_AGE_DIGEST_NOTE = (
    "<!-- renovate-release-age: digest first seen at least 7 days ago -->**Release age:** the "
    "central Renovate runner first saw this image tag on this digest at least 7 days ago, so the "
    "update may merge by itself once its checks pass."
)
NON_MAJOR_UPDATES = ["minor", "patch", "pin", "digest", "pinDigest"]
# Repositories whose automerged updates also arm GitHub-native auto-merge; each needs every
# pull request check required and an entry in .github-private's renovate-approval-policy.json.
NATIVE_AUTOMERGE_CANARIES = ["Rubio-Enterprises/riveroaks-scraper"]
HELD_POSTURE = {
    "draftPR": True,
    "automerge": False,
    "platformAutomerge": False,
    "prConcurrentLimit": 1,
    "branchConcurrentLimit": 1,
}
def _python_regex(pattern: str) -> re.Pattern[str]:
    """Compile a Renovate RE2 pattern with Python's named-group spelling."""
    return re.compile(pattern.replace("(?<", "(?P<"))


def _rule_with_group(group_name: str) -> dict[str, Any]:
    matches = [
        rule
        for rule in CONFIG["packageRules"]
        if rule.get("groupName") == group_name
    ]
    if len(matches) != 1:
        raise AssertionError(f"expected one {group_name!r} rule, found {len(matches)}")
    return matches[0]


def _selector_matches(selectors: list[str], value: str) -> bool:
    positive = [selector for selector in selectors if not selector.startswith("!")]
    negative = [selector[1:] for selector in selectors if selector.startswith("!")]

    def matches(selector: str) -> bool:
        if selector == "*":
            # Renovate's string matcher treats a bare `*` as every value, slashes included.
            return True
        regex = re.fullmatch(r"/(.*)/(i?)", selector)
        if regex is not None:
            flags = re.IGNORECASE if regex.group(2) else 0
            return re.search(regex.group(1), value, flags) is not None
        return selector == value

    return not any(map(matches, negative)) and (
        not positive or any(map(matches, positive))
    )


def _rule_matches(
    rule: dict[str, Any],
    dependency: dict[str, str],
    resolved: dict[str, Any],
) -> bool:
    selector_fields = {
        "matchManagers": "manager",
        "matchUpdateTypes": "updateType",
        "matchDepTypes": "depType",
        "matchDepNames": "depName",
        "matchPackageNames": "packageName",
        "matchFileNames": "fileName",
        "matchDatasources": "datasource",
        "matchRepositories": "repository",
    }
    for rule_field, dependency_field in selector_fields.items():
        if rule_field not in rule:
            continue
        value = dependency.get(dependency_field)
        if rule_field == "matchUpdateTypes" and value is not None and dependency.get("isBump"):
            # Renovate's update-type matcher also offers `bump` for a range bump.
            if not any(_selector_matches(rule[rule_field], kind) for kind in (value, "bump")):
                return False
            continue
        if value is None or not _selector_matches(rule[rule_field], value):
            return False

    current_value = rule.get("matchCurrentValue")
    if current_value is not None and not _selector_matches(
        [current_value], dependency.get("currentValue", "")
    ):
        return False

    compare_version = (
        dependency.get("lockedVersion")
        or dependency.get("currentVersion")
        or dependency.get("currentValue", "")
    )
    current_version = rule.get("matchCurrentVersion")
    if current_version is not None:
        if current_version == "<7":
            if int(dependency["currentVersion"].lstrip("v").split(".")[0]) >= 7:
                return False
        else:
            negate = current_version.startswith("!")
            pattern = current_version[2:-1] if negate else current_version[1:-1]
            matched = re.search(pattern, compare_version) is not None
            if matched == negate:
                return False

    expressions = rule.get("matchJsonata", [])
    matches = []
    for expression in expressions:
        # JSONata's $exists is true for a key holding null (checked against Renovate
        # 44.218.0's library), and every ungrouped update carries groupName: null,
        # so `$exists(groupName) = false` never matched and is unsupported here.
        if expression == UNGROUPED_EXPRESSION:
            matches.append(resolved.get("groupName") is None)
        elif expression == WAITS_FOR_PERSON_EXPRESSION:
            # Renovate evaluates matchJsonata against the config the earlier rules left.
            matches.append(resolved.get("automerge") is False)
        elif expression == UNGROUPED_AUTOMERGE_EXPRESSION:
            matches.append(
                resolved.get("groupName") is None and resolved.get("automerge") is True
            )
        elif expression == RELEASE_AGE_EXPRESSION:
            # The central runner's global rules set prBodyNotes before any preset rule.
            notes = resolved.get("prBodyNotes") or []
            matches.append(any(RELEASE_AGE_MARKER in note for note in notes))
        elif (group_in := GROUP_IN_EXPRESSION.match(expression)) is not None:
            # A repository rule that takes updates out of the preset's groups
            names = re.findall(r"'([^']*)'", group_in.group("names"))
            held = group_in.group("held") is None or resolved.get("automerge") is False
            matches.append(held and resolved.get("groupName") in names)
        else:
            raise AssertionError(f"unsupported test fixture JSONata: {expression}")
    if expressions and not any(matches):
        return False
    return True


# The package rules `config:best-practices` brings in through Renovate 45.1.0's
# `security:minimumReleaseAgeNpm` (lib/config/presets/internal/security.preset.ts).
# Renovate merges them before this preset's own rules.
INHERITED_NPM_AGE_RULES: list[dict[str, Any]] = [
    {"matchDatasources": ["npm"], "minimumReleaseAge": "3 days"},
    *(
        {"matchDatasources": ["npm"], "matchUpdateTypes": update_types, "minimumReleaseAge": None}
        for update_types in (
            ["lockFileMaintenance"],
            ["replacement"],
            ["pin"],
            ["bump", "lockfileUpdate", "rollback"],
        )
    ),
]


def _resolve_dependency(
    dependency: dict[str, Any],
    initial: dict[str, Any] | None = None,
    inherited: list[dict[str, Any]] | None = None,
    config: dict[str, Any] = CONFIG,
    repository_rules: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Resolve one update the way flatten.ts does in Renovate 45.1.0.

    A pass of every package rule, the update type's object (Renovate's default merged with
    the preset's), then a second pass. ``repository_rules`` follow the preset's rules, as a
    repository's own packageRules do.
    """
    resolved: dict[str, Any] = {
        # Renovate's option defaults put groupName: null on every upgrade config.
        "groupName": None,
        "automerge": False,
        "draftPR": False,
        "prConcurrentLimit": CONFIG["prConcurrentLimit"],
        "branchConcurrentLimit": CONFIG["branchConcurrentLimit"],
        "platformAutomerge": False,
        "minimumReleaseAge": CONFIG["minimumReleaseAge"],
        "minimumReleaseAgeBehaviour": "timestamp-required",
        "rangeStrategy": CONFIG["rangeStrategy"],
        "schedule": CONFIG.get("schedule", DEFAULT_SCHEDULE),
        "prPriority": 0,
    }
    if initial is not None:
        resolved.update(initial)
    resolved_fields = {
        "automerge",
        "draftPR",
        "prConcurrentLimit",
        "branchConcurrentLimit",
        "enabled",
        "groupName",
        "groupSlug",
        "minimumReleaseAge",
        "minimumReleaseAgeBehaviour",
        "platformAutomerge",
        "rangeStrategy",
        "allowedVersions",
        "pinDigests",
        "schedule",
        "prPriority",
    }
    rules = [*(inherited or []), *config["packageRules"], *(repository_rules or [])]

    def apply_rules() -> None:
        for rule in rules:
            if _rule_matches(rule, dependency, resolved):
                resolved.update(
                    {key: value for key, value in rule.items() if key in resolved_fields}
                )

    apply_rules()
    update_type = dependency.get("updateType")
    type_config = {
        **RENOVATE_UPDATE_TYPE_DEFAULTS.get(update_type, {}),
        **config.get(update_type, {}),
    }
    resolved.update({key: value for key, value in type_config.items() if key in resolved_fields})
    apply_rules()
    return resolved


class RenovateConfigContractTests(unittest.TestCase):
    def test_global_backlog_posture_is_exact(self) -> None:
        self.assertTrue(CONFIG["dependencyDashboard"])
        self.assertEqual(CONFIG["timezone"], "America/Chicago")
        # Temporary daily drain from 2026-11-25: restore schedule:weekends once the backlog
        # is below about 20, together with the hourly limits below.
        self.assertNotIn("schedule:weekends", CONFIG["extends"])
        self.assertNotIn("schedule", CONFIG)
        self.assertNotIn(":disableDependencyDashboard", CONFIG["extends"])
        # Temporary backlog drain from 2026-11-21; revert both to 1 afterwards.
        self.assertEqual(CONFIG["commitHourlyLimit"], 5)
        self.assertEqual(CONFIG["prHourlyLimit"], 5)
        self.assertEqual(CONFIG["prConcurrentLimit"], 5)
        self.assertEqual(CONFIG["branchConcurrentLimit"], 5)
        self.assertEqual(CONFIG["rebaseWhen"], "conflicted")
        self.assertEqual(CONFIG["minimumReleaseAge"], "7 days")

    def test_copier_is_retired(self) -> None:
        self.assertEqual(CONFIG["copier"], {"enabled": False})
        self.assertFalse((ROOT / "copier.json").exists())
        self.assertFalse(any("copier" in preset for preset in CONFIG["extends"]))
        for rule in CONFIG["packageRules"]:
            with self.subTest(rule=rule.get("description", rule.get("groupName"))):
                self.assertNotIn("copier", json.dumps(rule.get("matchManagers", [])))

    def test_only_the_canary_rule_arms_github_native_automerge(self) -> None:
        side_merge_rules = [
            rule
            for rule in CONFIG["packageRules"]
            if rule.get("automerge") is True
            and rule.get("platformAutomerge") is False
        ]
        self.assertEqual(len(side_merge_rules), 7)
        armed = [
            rule for rule in CONFIG["packageRules"] if rule.get("platformAutomerge") is True
        ]
        self.assertEqual(len(armed), 1)
        self.assertEqual(
            {key: value for key, value in armed[0].items() if key != "description"},
            {
                "matchRepositories": NATIVE_AUTOMERGE_CANARIES,
                "platformAutomerge": True,
            },
        )
        rules = CONFIG["packageRules"]
        # After every rule that turns native auto-merge off, before the held majors rule.
        canary = rules.index(armed[0])
        self.assertEqual(canary, len(rules) - 3)
        for rule in rules[canary + 1 :]:
            self.assertIsNot(rule.get("automerge"), True)

    def test_canary_repositories_arm_native_automerge_only_where_renovate_merges(self) -> None:
        patch = {
            "manager": "npm",
            "datasource": "npm",
            "depName": "vite",
            "packageName": "vite",
            "fileName": "package.json",
            "currentVersion": "8.1.0",
            "updateType": "patch",
        }
        for repository in NATIVE_AUTOMERGE_CANARIES:
            with self.subTest(repository=repository):
                armed = _resolve_dependency({**patch, "repository": repository})
                self.assertTrue(armed["automerge"])
                self.assertTrue(armed["platformAutomerge"])
                major = _resolve_dependency(
                    {**patch, "repository": repository, "updateType": "major"}
                )
                self.assertFalse(major["automerge"])
                self.assertFalse(major["platformAutomerge"])
        other = _resolve_dependency({**patch, "repository": "Rubio-Enterprises/org-ops"})
        self.assertTrue(other["automerge"])
        self.assertFalse(other["platformAutomerge"])

    def test_merge_confidence_tables_keep_the_update_column(self) -> None:
        rules = [rule for rule in CONFIG["packageRules"] if "prBodyColumns" in rule]
        self.assertEqual(len(rules), 1)
        rule = rules[0]
        # mergeConfidence:age-confidence-badges in Renovate 45.1.0 matches these exactly.
        self.assertEqual(
            rule["matchDatasources"],
            ["go", "maven", "npm", "nuget", "packagist", "pypi", "rubygems"],
        )
        self.assertEqual(rule["matchUpdateTypes"], ["patch", "minor", "major"])
        self.assertEqual(
            rule["prBodyColumns"], ["Package", "Update", "Change", "Age", "Confidence"]
        )
        self.assertEqual(
            set(rule) - {"description"},
            {"matchDatasources", "matchUpdateTypes", "prBodyColumns"},
        )

    def test_other_safe_class_updates_keep_renovate_side_merge(self) -> None:
        resolved = _resolve_dependency({
            "repository": "Rubio-Enterprises/org-ops",
            "manager": "npm",
            "depName": "vite",
            "packageName": "vite",
            "fileName": "package.json",
            "currentVersion": "8.1.0",
            "updateType": "patch",
        })
        self.assertTrue(resolved["automerge"])
        self.assertFalse(resolved["platformAutomerge"])

    def test_python_interpreter_pins_update_and_the_floor_is_held(self) -> None:
        dependency = {
            "repository": "Rubio-Enterprises/org-ops",
            "depName": "python",
            "packageName": "python",
            "currentVersion": "3.14.6",
            "updateType": "patch",
        }
        for manager, file_name in (
            ("asdf", ".tool-versions"),
            ("pyenv", ".python-version"),
        ):
            with self.subTest(manager=manager):
                # Runtime pins are repository-owned: Renovate proposes them.
                candidate = {**dependency, "manager": manager, "fileName": file_name}
                self.assertNotIn("enabled", _resolve_dependency(candidate))

        consumer_manifest = {
            **dependency,
            "manager": "pep621",
            "fileName": "pyproject.toml",
            "depType": "requires-python",
        }
        self.assertFalse(_resolve_dependency(consumer_manifest)["enabled"])
        self.assertNotIn(
            "enabled",
            _resolve_dependency(
                {**consumer_manifest, "packageName": "mypy", "depName": "mypy"}
            ),
        )
        self.assertNotIn(
            "enabled",
            _resolve_dependency({**consumer_manifest, "depType": "project.dependencies"}),
        )
        self.assertNotIn(
            "enabled",
            _resolve_dependency(
                {**dependency, "manager": "asdf", "fileName": "other/.tool-versions"}
            ),
        )
        self.assertNotIn(
            "enabled",
            _resolve_dependency(
                {**dependency, "manager": "asdf", "fileName": ".tool-versions", "depName": "go"}
            ),
        )

    def test_node_runtime_pins_update_and_the_published_floor_is_held(self) -> None:
        node = {
            "repository": "Rubio-Enterprises/pi-agent-browser-native",
            "depName": "node",
            "packageName": "node",
            "datasource": "node-version",
            "updateType": "patch",
        }
        # Renovate 44's npm manager extracts package.json engines.node as
        # depType "engines", depName "node"; that published floor is held.
        floor = {
            **node,
            "manager": "npm",
            "fileName": "package.json",
            "depType": "engines",
            "currentValue": ">=24.21.0",
        }
        self.assertFalse(_resolve_dependency(floor)["enabled"])

        # The image pin, other engines and other dependency types keep updating.
        for candidate in (
            {**node, "manager": "mise", "fileName": "image/mise.toml", "currentValue": "24.21.0"},
            {**floor, "depName": "npm", "packageName": "npm", "datasource": "npm"},
            {**floor, "depType": "devEngines.runtime"},
            {**floor, "depType": "volta"},
            {
                **floor,
                "depType": "devDependencies",
                "depName": "@types/node",
                "packageName": "@types/node",
                "datasource": "npm",
                "currentValue": "24.19.1",
            },
        ):
            with self.subTest(candidate=candidate):
                self.assertNotIn("enabled", _resolve_dependency(candidate))

    def test_python_minor_bumps_are_manual_and_patch_pins_automerge(self) -> None:
        pins = (
            ("mise", "image/mise.toml"),
            ("asdf", ".tool-versions"),
            ("pyenv", ".python-version"),
        )
        for manager, file_name in pins:
            dependency = {
                "repository": "Rubio-Enterprises/org-ops",
                "manager": manager,
                "depName": "python",
                "packageName": "python",
                "fileName": file_name,
                "currentVersion": "3.15.2",
            }
            with self.subTest(manager=manager, file=file_name):
                minor = _resolve_dependency({**dependency, "updateType": "minor"})
                self.assertNotIn("enabled", minor)
                self.assertFalse(minor["automerge"])
                self.assertFalse(minor["platformAutomerge"])
                patch = _resolve_dependency({**dependency, "updateType": "patch"})
                self.assertTrue(patch["automerge"])
                self.assertFalse(patch["platformAutomerge"])

        # Other runtimes, and other Python-named dependencies, keep the standing lane.
        for manager, name in (("mise", "node"), ("npm", "python"), ("pep621", "pytest")):
            with self.subTest(manager=manager, dep=name):
                resolved = _resolve_dependency({
                    "repository": "Rubio-Enterprises/org-ops",
                    "manager": manager,
                    "depName": name,
                    "packageName": name,
                    "fileName": "mise.toml",
                    "currentVersion": "24.1.0",
                    "updateType": "minor",
                })
                self.assertTrue(resolved["automerge"])

    def test_coupled_earendil_updates_keep_the_standing_policy(self) -> None:
        for update, version, held in (
            ("minor", "1.3.0", False), ("major", "1.3.0", True),
            ("patch", "0.9.0", False), ("major", "0.9.0", True),
        ):
            dependency = {
                "manager": "npm", "datasource": "npm", "depName": "@earendil-works/pi-ai",
                "packageName": "@earendil-works/pi-ai", "currentVersion": version,
                "updateType": update,
            }
            with self.subTest(update=update, version=version):
                result = _resolve_dependency(dependency)
                self.assertEqual(result["groupSlug"], "earendil-works-packages")
                self.assertEqual(result["draftPR"], held)
                self.assertEqual(result["automerge"], not held)
        group = _rule_with_group("earendil-works packages")
        self.assertFalse(group["separateMajorMinor"])
        self.assertFalse(_selector_matches(group["matchPackageNames"], "@earendil-works-other/pi-ai"))

    def test_dockerfile_python_manager_and_minor_hold(self) -> None:
        manager = next(item for item in CONFIG["customManagers"] if item.get("packageNameTemplate") == "python/cpython")
        self.assertEqual(manager["datasourceTemplate"], "github-tags")
        self.assertEqual(manager["extractVersionTemplate"], r"^v(?<version>\S+)")
        matcher = _python_regex(manager["matchStrings"][0])
        self.assertEqual(matcher.search("ENV UV_PYTHON=3.14.6\n").group("currentValue"), "3.14.6")
        for invalid in ("ENV UV_PYTHON_DOWNLOADS=never", "ENV UV_PYTHON=3.14", "# ENV UV_PYTHON=3.14.6"):
            self.assertIsNone(matcher.search(invalid))
        dependency = {"depName": "python", "packageName": "python/cpython", "datasource": "github-tags", "currentVersion": "3.14.6"}
        for manager_name in ("mise", "custom.regex"):
            for update, automerge in (("minor", False), ("patch", True), ("major", False)):
                with self.subTest(manager=manager_name, update=update):
                    resolved = _resolve_dependency({**dependency, "manager": manager_name, "updateType": update})
                    self.assertEqual(resolved["groupSlug"], "python-runtime")
                    self.assertEqual(resolved["automerge"], automerge)
                    self.assertEqual(resolved["draftPR"], update == "major")

    def test_docker_hub_python_image_joins_the_python_runtime_group(self) -> None:
        for name in ("python", "docker.io/python", "docker.io/library/python"):
            dependency = {"manager": "dockerfile", "datasource": "docker", "depName": name, "packageName": name, "currentVersion": "3.14.6"}
            for update, automerge in (("minor", False), ("patch", True), ("major", False)):
                with self.subTest(image=name, update=update):
                    resolved = _resolve_dependency({**dependency, "updateType": update})
                    self.assertEqual(resolved["groupSlug"], "python-runtime")
                    self.assertEqual(resolved["automerge"], automerge)
                    self.assertEqual(resolved["draftPR"], update == "major")
            # Digest updates change no Python version: they merge with the other images
            for update, slug in (("digest", "docker-stable-non-major"), ("pinDigest", "stable-dependency-pins")):
                with self.subTest(image=name, update=update):
                    resolved = _resolve_dependency({**dependency, "updateType": update})
                    self.assertEqual(resolved["groupSlug"], slug)
                    self.assertTrue(resolved["automerge"])
        # Other images, including other images named python, stay out of the Python group.
        # Docker Hub images keep the standing automerge and join the image group; images on
        # other registries are merged by a person on their own branches
        # (UndatedRegistryImageTests, DockerImageGroupTests).
        for name, automerge in (("node", True), ("ghcr.io/astral-sh/uv", False), ("ghcr.io/example/python", False), ("pypy", True)):
            with self.subTest(image=name):
                resolved = _resolve_dependency({"manager": "dockerfile", "datasource": "docker", "depName": name, "packageName": name, "currentVersion": "3.14.6", "updateType": "minor"})
                self.assertEqual(
                    resolved.get("groupSlug"), "docker-stable-non-major" if automerge else None
                )
                self.assertEqual(resolved["automerge"], automerge)

    def test_workflow_python_minor_does_not_hold_other_actions(self) -> None:
        dependency = {"manager": "github-actions", "depType": "uses-with", "datasource": "github-releases", "depName": "python", "packageName": "actions/python-versions", "currentVersion": "3.13.0"}
        minor = _resolve_dependency({**dependency, "updateType": "minor"})
        self.assertEqual(minor["groupSlug"], "workflow-python")
        self.assertFalse(minor["automerge"])
        patch = _resolve_dependency({**dependency, "updateType": "patch"})
        self.assertTrue(patch["automerge"])
        action = _resolve_dependency({**dependency, "depType": "action", "datasource": "github-tags", "depName": "actions/checkout", "packageName": "actions/checkout", "updateType": "minor"})
        self.assertEqual(action["groupSlug"], "github-actions")
        self.assertTrue(action["automerge"])

    def test_generated_sidecars_are_not_independent_manager_inputs(self) -> None:
        # ignorePaths replaces the inherited list from :ignoreModulesAndTests.
        self.assertEqual(CONFIG.get("ignorePaths"), [
            "**/node_modules/**", "**/bower_components/**", "**/vendor/**",
            "**/examples/**", "**/__tests__/**", "**/tests/**",
            "**/__fixtures__/**", "**/.mise/locks/**",
        ])
        for path in (
            "image/.mise/locks/pipx-pytest/9.2.0/pyproject.toml",
            "image/.mise/locks/pipx-pytest/9.2.0/uv.lock",
            "image/.mise/locks/npm-likec4/1.60.0/package.json",
            "mise/.mise/locks/npm-commitlint-cli/21.2.2/package.json",
            ".mise/locks/npm-playwright/1.65.0/aube-lock.yaml",
        ):
            with self.subTest(path=path):
                self.assertTrue(any(PurePosixPath(path).full_match(pattern)
                                    for pattern in CONFIG["ignorePaths"]))
        # test/ is scanned: a repository's custom manager may keep a fixture there in
        # step with the pin it mirrors (dotfiles scripts/test/fixtures/).
        for path in ("pyproject.toml", "uv.lock", "package.json", "image/mise.toml",
                     "image/mise.lock", "src/package.json",
                     "scripts/test/fixtures/pi-kept-package-records.toml"):
            with self.subTest(path=path):
                self.assertFalse(any(PurePosixPath(path).full_match(pattern)
                                     for pattern in CONFIG["ignorePaths"]))

    def test_sidecar_pins_and_mise_maintenance_keep_their_update_path(self) -> None:
        self.assertTrue(CONFIG.get("mise", {}).get("enabled", True))
        self.assertTrue(CONFIG.get("lockFileMaintenance", {}).get("enabled", True))
        self.assertTrue(CONFIG["mise"].get("lockFileMaintenance", {}).get("enabled", True))
        for name, version in (("pipx:pytest", "9.1.1"), ("npm:likec4", "1.59.4")):
            for update in ("minor", "patch", "lockFileMaintenance"):
                with self.subTest(name=name, update=update):
                    resolved = _resolve_dependency({
                        "manager": "mise", "depName": name, "packageName": name,
                        "fileName": "image/mise.toml", "currentVersion": version,
                        "updateType": update,
                    })
                    self.assertTrue(resolved.get("enabled", True))
                    self.assertTrue(resolved["automerge"])
                    self.assertFalse(resolved["platformAutomerge"])

    def test_image_mise_updates_follow_the_standing_runtime_policy(self) -> None:
        for name, version in (
            ("rust", "1.95.0"),
            ("node", "24.1.0"),
            ("python", "3.14.6"),
            ("go", "1.25.0"),
            ("pnpm", "10.0.0"),
            ("node", "0.9.0"),
            ("node", "v0.9.0"),
        ):
            for update in ("major", "minor", "patch", "pin", "digest", "pinDigest"):
                with self.subTest(name=name, version=version, update=update):
                    resolved = _resolve_dependency({
                        "manager": "mise",
                        "depName": name,
                        "packageName": name,
                        "fileName": "image/mise.toml",
                        "currentVersion": version,
                        "updateType": update,
                    })
                    held = update == "major"
                    python_minor = name == "python" and update == "minor"
                    self.assertNotIn("enabled", resolved)
                    self.assertEqual(resolved["automerge"], not (held or python_minor))
                    self.assertFalse(resolved["platformAutomerge"])
                    self.assertEqual(resolved["draftPR"], held)
                    self.assertEqual(resolved["prConcurrentLimit"], 1 if held else 5)
                    self.assertEqual(resolved["branchConcurrentLimit"], 1 if held else 5)
                    self.assertEqual(
                        resolved["minimumReleaseAge"], None if update == "pin" else "7 days"
                    )

    def test_image_pin_policy_keeps_other_locations_and_managers_unchanged(self) -> None:
        for manager, file_name in (
            ("mise", "image/mise.toml"),
            ("mise", "mise.toml"),
            ("mise", "other/image/mise.toml"),
            ("npm", "image/mise.toml"),
        ):
            with self.subTest(manager=manager, file=file_name):
                resolved = _resolve_dependency({
                    "manager": manager,
                    "depName": "node",
                    "packageName": "node",
                    "fileName": file_name,
                    "currentVersion": "24.1.0",
                    "updateType": "patch",
                })
                self.assertNotIn("enabled", resolved)
                self.assertTrue(resolved["automerge"])
                self.assertFalse(resolved["platformAutomerge"])
                self.assertFalse(resolved["draftPR"])
                self.assertEqual(resolved["minimumReleaseAge"], "7 days")

    def test_image_lock_maintenance_keeps_the_standing_automerge_policy(self) -> None:
        for file_name in ("image/mise.toml", "image/mise.lock"):
            with self.subTest(file=file_name):
                resolved = _resolve_dependency({
                    "manager": "mise",
                    "fileName": file_name,
                    "updateType": "lockFileMaintenance",
                })
                self.assertNotIn("enabled", resolved)
                self.assertTrue(resolved["automerge"])
                self.assertFalse(resolved["platformAutomerge"])
                self.assertFalse(resolved["draftPR"])
                self.assertEqual(resolved["minimumReleaseAge"], "0 days")

    def test_host_first_main_images_pin_and_automerge_in_any_dockerfile(self) -> None:
        group = "standards base and runner images"
        rule = _rule_with_group(group)
        self.assertNotIn("schedule", rule)
        self.assertNotIn("automergeSchedule", rule)

        for repository in (
            "Rubio-Enterprises/org-ops",
            "Rubio-Enterprises/daily-routine",
            "Rubio-Enterprises/opentabs",
            "another-owner/consumer",
        ):
            for name in ("base", "runner"):
                package = f"ghcr.io/rubio-enterprises/{name}"
                dependency = {
                    "repository": repository,
                    "manager": "dockerfile",
                    "datasource": "docker",
                    "depName": package,
                    "packageName": package,
                    "currentValue": "main",
                }
                for update in ({}, {"updateType": "pinDigest"}, {"updateType": "digest"}):
                    with self.subTest(repository=repository, name=name, update=update):
                        resolved = _resolve_dependency({**dependency, **update})
                        self.assertTrue(resolved["enabled"])
                        self.assertTrue(resolved["pinDigests"])
                        self.assertEqual(resolved["groupName"], group)
                        self.assertEqual(resolved["groupSlug"], "standards-base-and-runner")
                        self.assertEqual(resolved["schedule"], DEFAULT_SCHEDULE)
                        self.assertIsNone(resolved["minimumReleaseAge"])
                        self.assertTrue(resolved["automerge"])
                        self.assertFalse(resolved["platformAutomerge"])
                        self.assertFalse(resolved["draftPR"])
        self.assertNotIn("matchRepositories", rule)

    def test_host_first_main_images_float_outside_dockerfiles(self) -> None:
        for manager in ("docker-compose", "devcontainer", "custom.regex", "github-actions"):
            for name in ("base", "runner"):
                for update in (None, "major", "minor", "patch", "digest", "pinDigest"):
                    with self.subTest(manager=manager, name=name, update=update):
                        package = f"ghcr.io/rubio-enterprises/{name}"
                        dependency = {
                            "repository": "Rubio-Enterprises/org-ops",
                            "manager": manager,
                            "datasource": "docker",
                            "depName": package,
                            "packageName": package,
                            "currentValue": "main",
                        }
                        if update is not None:
                            dependency["updateType"] = update
                        resolved = _resolve_dependency(dependency, {"pinDigests": True})
                        self.assertFalse(resolved.get("enabled", True))
                        self.assertFalse(resolved["pinDigests"])
                        self.assertNotEqual(resolved.get("groupSlug"), "standards-base-and-runner")
                        self.assertEqual(resolved["schedule"], DEFAULT_SCHEDULE)

    def test_host_first_float_rule_preserves_release_pins_and_other_images(self) -> None:
        dependency = {
            "repository": "Rubio-Enterprises/org-ops",
            "manager": "dockerfile",
            "datasource": "docker",
            "depName": "ghcr.io/rubio-enterprises/base",
            "packageName": "ghcr.io/rubio-enterprises/base",
            "currentValue": "main",
            "currentVersion": "main",
            "updateType": "pinDigest",
        }
        for changes in (
            {"currentValue": "v5.0.5", "currentVersion": "5.0.5"},
            {"currentValue": "main-backup"},
            {"packageName": "ghcr.io/rubio-enterprises/base-extra"},
            {"packageName": "ghcr.io/rubio-enterprises/runner-extra"},
            {"packageName": "ghcr.io/rubio-enterprises/app"},
            {"packageName": "ghcr.io/other/base"},
            {"packageName": "ghcr.io/rubio-enterprises-x/base"},
            {"packageName": "rubio-enterprises/base"},
            {"packageName": "docker.io/library/ubuntu"},
            {"datasource": "github-tags"},
        ):
            with self.subTest(changes=changes):
                resolved = _resolve_dependency(
                    {**dependency, **changes}, {"pinDigests": True}
                )
                self.assertTrue(resolved.get("enabled", True))
                self.assertTrue(resolved["pinDigests"])
                self.assertNotEqual(resolved["groupName"], "standards base and runner images")
                self.assertEqual(resolved["schedule"], DEFAULT_SCHEDULE)

    def test_python_dev_tools_are_exact_pins_only_in_dev_groups(self) -> None:
        dependency = {
            "repository": "Rubio-Enterprises/avr",
            "manager": "pep621",
            "depName": "mypy",
            "packageName": "mypy",
            "fileName": "pyproject.toml",
            "depType": "dependency-groups",
            "currentVersion": "0.16.7",
            "updateType": "patch",
        }
        for dep_type in ("dependency-groups", "tool.uv.dev-dependencies"):
            for name in ("pytest", "pytest-cov", "mypy", "pyright", "coverage", "hypothesis"):
                with self.subTest(dep_type=dep_type, name=name):
                    resolved = _resolve_dependency(
                        {**dependency, "depType": dep_type, "depName": name, "packageName": name}
                    )
                    self.assertEqual(resolved["rangeStrategy"], "pin")
                    self.assertEqual(resolved["minimumReleaseAge"], "7 days")

        for changes in (
            {"depType": "project.dependencies"},
            {"depType": "project.optional-dependencies"},
            {"packageName": "typer", "depName": "typer"},
            {"manager": "pip_requirements", "fileName": "requirements.txt"},
        ):
            with self.subTest(changes=changes):
                self.assertEqual(_resolve_dependency({**dependency, **changes})["rangeStrategy"], "bump")

    def test_pins_alone_skip_the_soak(self) -> None:
        # Renovate gives `pin` updates no release timestamp (renovatebot/renovate#40288),
        # so a soaked pin would wait on renovate/stability-days forever.
        dependency = {
            "repository": "Rubio-Enterprises/avr",
            "manager": "pep621",
            "datasource": "pypi",
            "depName": "mypy",
            "packageName": "mypy",
            "fileName": "pyproject.toml",
            "depType": "dependency-groups",
            "currentVersion": "0.16.4",
            "updateType": "pin",
        }
        for changes in (
            {},
            {"depType": "tool.uv.dev-dependencies"},
            {"depType": "project.dependencies"},
            {"packageName": "black", "depName": "black"},
            {"currentVersion": "2.4.1"},
            {"manager": "npm", "datasource": "npm", "fileName": "package.json"},
            {"manager": "cargo", "datasource": "crate", "fileName": "Cargo.toml"},
        ):
            with self.subTest(changes=changes):
                self.assertIsNone(_resolve_dependency({**dependency, **changes})["minimumReleaseAge"])

        for update in ("patch", "minor", "major", "digest", "pinDigest"):
            with self.subTest(update=update):
                self.assertEqual(
                    _resolve_dependency({**dependency, "updateType": update})["minimumReleaseAge"],
                    "7 days",
                )

    def test_starter_workflow_pins_advance_only_through_the_package(self) -> None:
        dependency = {
            "repository": "Rubio-Enterprises/org-ops",
            "manager": "github-actions",
            "depName": "jdx/mise-action",
            "packageName": "jdx/mise-action",
            "currentVersion": "4.0.0",
            "updateType": "digest",
        }
        first_party = {"depName": "Rubio-Enterprises/.github", "packageName": "Rubio-Enterprises/.github"}
        file_name = ".github/workflows/standards.yml"
        self.assertFalse(_resolve_dependency({**dependency, "fileName": file_name})["enabled"])
        self.assertFalse(
            _resolve_dependency({**dependency, **first_party, "fileName": file_name})["enabled"]
        )
        # The injected Required Workflow in .github is not a starter copy.
        injected = _resolve_dependency(
            {**dependency, "repository": "Rubio-Enterprises/.github", "fileName": file_name}
        )
        self.assertTrue(injected.get("enabled", True))

        hand_authored = _resolve_dependency({**dependency, "fileName": ".github/workflows/deploy.yml"})
        self.assertTrue(hand_authored.get("enabled", True))

    def test_first_party_actions_are_disabled_in_every_caller(self) -> None:
        dependency = {
            "manager": "github-actions",
            "depName": "Rubio-Enterprises/.github",
            "packageName": "Rubio-Enterprises/.github",
            "currentVersion": "main",
        }
        for filename in (".github/workflows/testflight-release.yml",
                         ".github/workflows/test-gate.yml",
                         ".github/workflows/custom.yml", "actions/example/action.yml"):
            for update in ("major", "minor", "digest", "pin", "pinDigest"):
                with self.subTest(filename=filename, update=update):
                    resolved = _resolve_dependency({
                        **dependency, "fileName": filename, "updateType": update,
                    }, {"pinDigests": True})
                    self.assertFalse(resolved["enabled"])
                    self.assertFalse(resolved["pinDigests"])

    def test_first_party_exception_does_not_match_other_dependencies(self) -> None:
        self.assertIn("helpers:pinGitHubActionDigests", CONFIG["extends"])
        for dependency in ("actions/checkout", "jdx/mise-action",
                           "Rubio-Enterprises/.github-private",
                           "Rubio-Enterprises/other", "other/.github"):
            with self.subTest(dependency=dependency):
                resolved = _resolve_dependency({
                    "manager": "github-actions",
                    "depName": dependency, "packageName": dependency,
                    "fileName": ".github/workflows/testflight-release.yml",
                    "currentVersion": "4.0.0", "updateType": "digest",
                }, {"pinDigests": True})
                self.assertTrue(resolved.get("enabled", True))
                self.assertTrue(resolved["pinDigests"])
        resolved = _resolve_dependency({
            "manager": "custom.regex", "depName": "Rubio-Enterprises/.github",
            "fileName": "manifest.toml", "currentVersion": "4.0.0",
            "updateType": "digest",
        }, {"pinDigests": True})
        self.assertTrue(resolved.get("enabled", True))
        self.assertTrue(resolved["pinDigests"])

    def test_dev_tool_majors_are_held_and_zero_x_follows_the_pre_one_policy(self) -> None:
        dependency = {
            "repository": "Rubio-Enterprises/avr",
            "manager": "pep621",
            "depName": "mypy",
            "packageName": "mypy",
            "fileName": "pyproject.toml",
            "depType": "dependency-groups",
            "currentVersion": "0.16.7",
            "updateType": "major",
        }
        for repository in (
            "Rubio-Enterprises/avr",
            "Rubio-Enterprises/standards",
            "Rubio-Enterprises/.github",
            "Rubio-Enterprises/.github-private",
        ):
            for current, update in (
                ("0.16.7", "patch"), ("v0.16.7", "minor"),
                ("0.16.7", "pin"), ("0.16.7", "major"), ("9.1.1", "major"),
            ):
                with self.subTest(repository=repository, current=current, update=update):
                    resolved = _resolve_dependency({
                        **dependency, "repository": repository,
                        "currentVersion": current, "updateType": update,
                    })
                    if update != "major":
                        self.assertTrue(resolved["automerge"])
                        self.assertFalse(resolved["platformAutomerge"])
                        self.assertFalse(resolved["draftPR"])
                    else:
                        self.assertEqual(
                            {key: resolved[key] for key in HELD_POSTURE}, HELD_POSTURE
                        )
                    self.assertEqual(resolved["rangeStrategy"], "pin")
                    self.assertEqual(
                        resolved["minimumReleaseAge"], None if update == "pin" else "7 days"
                    )

    def test_typescript_seven_hold_only_affects_older_repos(self) -> None:
        dependency = {
            "repository": "Rubio-Enterprises/static-webpage-template",
            "manager": "npm",
            "depName": "typescript",
            "packageName": "typescript",
            "fileName": "package.json",
            "currentVersion": "6.0.0",
            "updateType": "major",
        }
        self.assertEqual(_resolve_dependency(dependency)["allowedVersions"], "<7")
        self.assertEqual(
            _resolve_dependency({**dependency, "currentVersion": "5.9.3"})["allowedVersions"],
            "<7",
        )
        self.assertNotIn(
            "allowedVersions",
            _resolve_dependency({**dependency, "currentVersion": "7.0.2", "updateType": "patch"}),
        )
        self.assertNotIn(
            "allowedVersions",
            _resolve_dependency({**dependency, "packageName": "typescript-eslint", "depName": "typescript-eslint"}),
        )

    def test_one_held_rule_is_last_and_cannot_be_rearmed(self) -> None:
        rules = CONFIG["packageRules"]
        held_rules = [rule for rule in rules if rule.get("draftPR") is True]
        self.assertEqual(len(held_rules), 1)
        self.assertIs(held_rules[0], rules[-1])
        self.assertEqual(rules[-1].get("matchUpdateTypes"), ["major"])
        self.assertEqual(
            {key: rules[-1][key] for key in HELD_POSTURE}, HELD_POSTURE
        )
        self.assertEqual(
            {key for key in rules[-1] if key.startswith("match")}, {"matchUpdateTypes"}
        )

    def test_only_approved_rules_hold_updates(self) -> None:
        def held_rules(value: Any) -> Iterator[dict[str, Any]]:
            if isinstance(value, dict):
                if (
                    value.get("automerge") is False
                    or value.get("draftPR") is True
                    or value.get("dependencyDashboardApproval") is True
                    or value.get("prCreation") == "approval"
                    or "allowedVersions" in value
                ):
                    yield {key: item for key, item in value.items() if key != "description"}
                for child in value.values():
                    yield from held_rules(child)
            elif isinstance(value, list):
                for child in value:
                    yield from held_rules(child)

        manual = {"automerge": False, "platformAutomerge": False}
        python_minor = {**manual, "matchUpdateTypes": ["minor"]}
        undated = {**manual, "minimumReleaseAgeBehaviour": "timestamp-optional",
                   "matchDatasources": ["docker"]}
        self.assertCountEqual(list(held_rules(CONFIG)), [
            {"matchPackageNames": ["typescript"], "matchCurrentVersion": "<7",
             "allowedVersions": "<7"},
            {**python_minor, "matchManagers": ["mise", "asdf", "pyenv"],
             "matchDepNames": ["python"]},
            {"automerge": False, "matchManagers": ["gomod"], "matchDepNames": ["go"],
             "matchUpdateTypes": ["minor", "major"]},
            {**python_minor, "matchManagers": ["github-actions"], "matchDepNames": ["python"],
             "matchDepTypes": ["uses-with"], "matchDatasources": ["github-releases"],
             "matchPackageNames": ["actions/python-versions"]},
            {**python_minor, "matchManagers": ["custom.regex"], "matchDepNames": ["python"],
             "matchDatasources": ["github-tags"], "matchPackageNames": ["python/cpython"]},
            {**python_minor, "matchDatasources": ["docker"],
             "matchPackageNames": ["python", "docker.io/python", "docker.io/library/python"]},
            {**undated, "matchPackageNames": [
                r"/^[^/]*[.:][^/]*\//",
                r"!/^(docker\.io|index\.docker\.io|registry-1\.docker\.io)\//i",
                r"!/^ghcr\.io\/rubio-enterprises\//i",
            ]},
            {**undated, "matchUpdateTypes": ["digest", "pinDigest"],
             "matchPackageNames": [
                 r"/^(([^/.:]+(/|$))|((docker\.io|index\.docker\.io|registry-1\.docker\.io)/))/i",
             ]},
            {**HELD_POSTURE, "matchUpdateTypes": ["major"]},
        ])

    def test_dashboard_approval_is_absent_from_all_local_presets(self) -> None:
        def check(value: Any) -> None:
            if isinstance(value, dict):
                self.assertNotIn("dependencyDashboardApproval", value)
                for child in value.values():
                    check(child)
            elif isinstance(value, list):
                for child in value:
                    check(child)
            elif isinstance(value, str):
                self.assertNotIn("approveMajorUpdates", value)
                self.assertNotIn("dependencyDashboardApproval", value)

        for path in ("default.json", "renovate.json"):
            with self.subTest(path=path):
                check(json.loads((ROOT / path).read_text(encoding="utf-8")))

    def test_stable_and_pre_one_groups_resolve_to_distinct_branches(self) -> None:
        fixtures = [
            (
                "stable npm",
                {
                    "manager": "npm",
                    "depName": "stable-npm",
                    "packageName": "stable-npm",
                    "fileName": "package.json",
                    "currentVersion": "1.2.3",
                    "updateType": "patch",
                },
                "stable non-major npm dependencies",
                "npm-stable-non-major",
            ),
            (
                "plain pre-1.0 npm",
                {
                    "manager": "npm",
                    "depName": "zero-npm",
                    "packageName": "zero-npm",
                    "fileName": "package.json",
                    "currentVersion": "0.8.0",
                    "updateType": "minor",
                },
                "pre-1.0 npm dependencies",
                "npm-pre-1-0",
            ),
            (
                "v-prefixed pre-1.0 npm",
                {
                    "manager": "npm",
                    "depName": "v-zero-npm",
                    "packageName": "v-zero-npm",
                    "fileName": "package.json",
                    "currentVersion": "v0.8.0",
                    "updateType": "patch",
                },
                "pre-1.0 npm dependencies",
                "npm-pre-1-0",
            ),
            (
                "stable Cargo",
                {
                    "manager": "cargo",
                    "depName": "stable-cargo",
                    "packageName": "stable-cargo",
                    "fileName": "Cargo.toml",
                    "currentVersion": "2.1.0",
                    "updateType": "minor",
                },
                "stable non-major cargo dependencies",
                "cargo-stable-non-major",
            ),
            (
                "plain pre-1.0 Cargo",
                {
                    "manager": "cargo",
                    "depName": "zero-cargo",
                    "packageName": "zero-cargo",
                    "fileName": "Cargo.toml",
                    "currentVersion": "0.4.0",
                    "updateType": "patch",
                },
                "pre-1.0 cargo dependencies",
                "cargo-pre-1-0",
            ),
            (
                "v-prefixed pre-1.0 Cargo",
                {
                    "manager": "cargo",
                    "depName": "v-zero-cargo",
                    "packageName": "v-zero-cargo",
                    "fileName": "Cargo.toml",
                    "currentVersion": "v0.4.0",
                    "updateType": "minor",
                },
                "pre-1.0 cargo dependencies",
                "cargo-pre-1-0",
            ),
            (
                "stable pin",
                {
                    "manager": "pep621",
                    "depName": "stable-pin",
                    "packageName": "stable-pin",
                    "fileName": "pyproject.toml",
                    "currentVersion": "3.0.0",
                    "updateType": "pin",
                },
                "stable dependency pins",
                "stable-dependency-pins",
            ),
            (
                "plain pre-1.0 pin",
                {
                    "manager": "pep621",
                    "depName": "zero-pin",
                    "packageName": "zero-pin",
                    "fileName": "pyproject.toml",
                    "currentVersion": "0.12.0",
                    "updateType": "pin",
                },
                "pre-1.0 dependency pins",
                "pre-1-0-dependency-pins",
            ),
            (
                "v-prefixed pre-1.0 pin",
                {
                    "manager": "pep621",
                    "depName": "v-zero-pin",
                    "packageName": "v-zero-pin",
                    "fileName": "pyproject.toml",
                    "currentVersion": "v0.12.0",
                    "updateType": "pin",
                },
                "pre-1.0 dependency pins",
                "pre-1-0-dependency-pins",
            ),
        ]

        slugs_by_group: dict[str, str] = {}
        for fixture_name, dependency, expected_group, expected_slug in fixtures:
            with self.subTest(fixture=fixture_name):
                resolved = _resolve_dependency(dependency)
                self.assertEqual(resolved["groupName"], expected_group)
                self.assertEqual(resolved["groupSlug"], expected_slug)
                self.assertTrue(resolved["automerge"])
                self.assertFalse(resolved["platformAutomerge"])
                self.assertEqual(
                    resolved["minimumReleaseAge"],
                    None if dependency["updateType"] == "pin" else "7 days",
                )
                self.assertFalse(resolved["draftPR"])
                slugs_by_group[expected_group] = expected_slug

        self.assertEqual(len(slugs_by_group), len(set(slugs_by_group.values())))

    def test_only_majors_get_the_draft_posture(self) -> None:
        fixtures = [
            (
                "stable patch remains automatic",
                {
                    "manager": "npm",
                    "depName": "stable-patch",
                    "packageName": "stable-patch",
                    "fileName": "package.json",
                    "currentVersion": "1.2.3",
                    "updateType": "patch",
                },
                False,
            ),
            (
                "stable major is held",
                {
                    "manager": "npm",
                    "depName": "stable-major",
                    "packageName": "stable-major",
                    "fileName": "package.json",
                    "currentVersion": "1.2.3",
                    "updateType": "major",
                },
                True,
            ),
            (
                "pre-one patch is automatic",
                {
                    "manager": "cargo",
                    "depName": "unstable-crate",
                    "packageName": "unstable-crate",
                    "fileName": "Cargo.toml",
                    "currentVersion": "0.9.0",
                    "updateType": "patch",
                },
                False,
            ),
            (
                "v-prefixed pre-one minor is automatic",
                {
                    "manager": "dockerfile",
                    "depName": "unstable-image",
                    "packageName": "unstable-image",
                    "fileName": "Dockerfile",
                    "currentVersion": "v0.9.0",
                    "updateType": "minor",
                },
                False,
            ),
            (
                "pre-one major is held",
                {
                    "manager": "cargo",
                    "depName": "unstable-crate",
                    "packageName": "unstable-crate",
                    "fileName": "Cargo.toml",
                    "currentVersion": "0.9.0",
                    "updateType": "major",
                },
                True,
            ),
            (
                "v-prefixed pre-one pinDigest is automatic",
                {
                    "manager": "custom.regex",
                    "datasource": "github-tags",
                    "depName": "org/tool",
                    "packageName": "org/tool",
                    "fileName": "tools.toml",
                    "currentVersion": "v0.9.0",
                    "updateType": "pinDigest",
                },
                False,
            ),
        ]

        for fixture_name, dependency, held in fixtures:
            with self.subTest(fixture=fixture_name):
                resolved = _resolve_dependency(dependency)
                self.assertEqual(resolved["draftPR"], held)
                self.assertEqual(resolved["automerge"], not held)
                self.assertEqual(resolved["prConcurrentLimit"], 1 if held else 5)
                self.assertEqual(resolved["branchConcurrentLimit"], 1 if held else 5)

    def test_held_posture_survives_all_group_and_fast_lane_overrides(self) -> None:
        fixtures = (
            ("npm", "zero-npm", "package.json", "npm"),
            ("cargo", "zero-crate", "Cargo.toml", "crate"),
            ("custom.regex", "jdx/mise", ".github/workflows/e2e.yml", "github-releases"),
            ("custom.regex", "astral-sh/uv", ".github/workflows/e2e.yml", "github-releases"),
            ("npm", "typescript", "package.json", "npm"),
            ("pep621", "typer", "pyproject.toml", "pypi"),
            ("pep621", "rubio-cli-kit", "pyproject.toml", "pypi"),
            ("custom.regex", "Rubio-Enterprises/org-ops", "home/.chezmoidata/uv-tools.toml", "github-tags"),
            ("gomod", "go", "go.mod", "golang-version"),
            ("gomod", "github.com/Rubio-Enterprises/example", "go.mod", "go"),
            ("devcontainer", "ghcr.io/rubio-enterprises/features/example", ".devcontainer/devcontainer.json", "docker"),
            ("github-actions", "actions/checkout", ".github/workflows/test-gate.yml", "github-tags"),
        )
        for manager, name, filename, datasource in fixtures:
            for current in ("1.2.3", "v1.2.3", "0.9.0", "v0.9.0"):
                with self.subTest(name=name, current=current):
                    resolved = _resolve_dependency({
                        "manager": manager, "depName": name, "packageName": name,
                        "fileName": filename, "datasource": datasource,
                        "currentVersion": current, "updateType": "major",
                    }, {"automerge": True, "platformAutomerge": True})
                    self.assertEqual(
                        {key: resolved[key] for key in HELD_POSTURE}, HELD_POSTURE
                    )

    def test_pre_one_minor_and_patch_inherit_the_standing_automerge_policy(self) -> None:
        first_party = {
            "Rubio-Enterprises/org-ops",
            "github.com/Rubio-Enterprises/example",
            "ghcr.io/rubio-enterprises/features/example",
        }
        fixtures = (
            ("npm", "zero-npm", "package.json", "npm"),
            ("cargo", "zero-crate", "Cargo.toml", "crate"),
            ("custom.regex", "jdx/mise", ".github/workflows/e2e.yml", "github-releases"),
            ("custom.regex", "astral-sh/uv", ".github/workflows/e2e.yml", "github-releases"),
            ("npm", "typescript", "package.json", "npm"),
            ("pep621", "typer", "pyproject.toml", "pypi"),
            ("pep621", "rubio-cli-kit", "pyproject.toml", "pypi"),
            ("custom.regex", "Rubio-Enterprises/org-ops", "home/.chezmoidata/uv-tools.toml", "github-tags"),
            ("gomod", "github.com/Rubio-Enterprises/example", "go.mod", "go"),
            ("devcontainer", "ghcr.io/rubio-enterprises/features/example", ".devcontainer/devcontainer.json", "docker"),
            ("github-actions", "actions/checkout", ".github/workflows/test-gate.yml", "github-tags"),
            ("custom.regex", "aqua:vercel-labs/agent-browser", "home/.chezmoidata/mise_tools.toml", "github-releases"),
        )
        for manager, name, filename, datasource in fixtures:
            for current in ("0.9.0", "v0.9.0"):
                for update in ("minor", "patch"):
                    with self.subTest(name=name, current=current, update=update):
                        resolved = _resolve_dependency({
                            "manager": manager, "depName": name, "packageName": name,
                            "fileName": filename, "datasource": datasource,
                            "currentVersion": current, "updateType": update,
                        }, {"platformAutomerge": True})
                        self.assertTrue(resolved["automerge"])
                        self.assertFalse(resolved["platformAutomerge"])
                        self.assertFalse(resolved["draftPR"])
                        self.assertEqual(resolved["prConcurrentLimit"], 5)
                        self.assertEqual(resolved["branchConcurrentLimit"], 5)
                        self.assertEqual(
                            resolved["minimumReleaseAge"],
                            None if name in first_party else "7 days",
                        )

    def test_python_minor_hold_outranks_the_pre_one_rule(self) -> None:
        dependency = {
            "manager": "mise", "depName": "python", "packageName": "python",
            "fileName": "image/mise.toml", "currentVersion": "0.9.0",
        }
        self.assertFalse(_resolve_dependency({**dependency, "updateType": "minor"})["automerge"])
        self.assertTrue(_resolve_dependency({**dependency, "updateType": "patch"})["automerge"])

    def test_pre_one_rule_sits_between_the_standing_rule_and_the_named_holds(self) -> None:
        rules = CONFIG["packageRules"]
        standing = next(
            index for index, rule in enumerate(rules)
            if rule.get("description", "").startswith("Standing automerge")
        )
        pre_one = rules[standing + 1]
        self.assertEqual(
            {key: value for key, value in pre_one.items() if key != "description"},
            {
                "matchUpdateTypes": ["minor", "patch", "pin", "digest", "pinDigest"],
                "matchCurrentVersion": "/^v?0/",
                "automerge": True,
                "platformAutomerge": False,
            },
        )
        for index, rule in enumerate(rules):
            if rule.get("automerge") is False and index != len(rules) - 1:
                with self.subTest(rule=rule.get("groupName", rule.get("matchDepNames"))):
                    self.assertGreater(index, standing + 1)

    def test_pre_one_digests_inherit_the_standing_automerge_policy(self) -> None:
        dependency = {
            "manager": "custom.regex", "datasource": "github-tags",
            "depName": "example/tool", "packageName": "example/tool",
            "fileName": "tools.toml",
        }
        for current in ("0.9.1", "v0.9.1"):
            for update in ("digest", "pinDigest"):
                with self.subTest(current=current, update=update):
                    resolved = _resolve_dependency({
                        **dependency, "currentVersion": current, "updateType": update,
                    })
                    self.assertTrue(resolved["automerge"])
                    self.assertFalse(resolved["draftPR"])
                    self.assertFalse(resolved["platformAutomerge"])
                    self.assertEqual(resolved["minimumReleaseAge"], "7 days")

    def test_stable_pin_digest_inherits_the_soaked_safe_lane(self) -> None:
        standing = next(
            rule
            for rule in CONFIG["packageRules"]
            if rule.get("description", "").startswith("Standing automerge")
        )
        self.assertEqual(
            set(standing["matchUpdateTypes"]),
            {"minor", "patch", "pin", "digest", "pinDigest"},
        )
        self.assertEqual(standing["matchCurrentVersion"], "!/^v?0/")

        resolved = _resolve_dependency(
            {
                "manager": "dockerfile",
                "depName": "stable-image",
                "packageName": "stable-image",
                "fileName": "Dockerfile",
                "currentVersion": "4.5.6",
                "updateType": "pinDigest",
            }
        )
        self.assertTrue(resolved["automerge"])
        self.assertFalse(resolved["platformAutomerge"])
        self.assertEqual(resolved["minimumReleaseAge"], "7 days")

    def test_go_directive_feature_versions_require_review_but_patches_automerge(self) -> None:
        dependency = {
            "manager": "gomod", "depName": "go", "packageName": "go",
            "fileName": "go.mod", "datasource": "golang-version", "currentVersion": "1.26.6",
        }
        for dep_type in ("golang", "toolchain"):
            for update in ("patch", "minor", "major"):
                with self.subTest(dep_type=dep_type, update=update):
                    resolved = _resolve_dependency({
                        **dependency, "depType": dep_type, "updateType": update,
                    })
                    self.assertEqual(resolved["automerge"], update == "patch")
                    self.assertEqual(resolved["draftPR"], update == "major")
                    self.assertFalse(resolved["platformAutomerge"])
                    self.assertEqual(resolved["minimumReleaseAge"], "7 days")

        module_dependency = _resolve_dependency(
            {
                "manager": "gomod",
                "depName": "github.com/example/dependency",
                "packageName": "github.com/example/dependency",
                "fileName": "go.mod",
                "currentVersion": "1.26.6",
                "updateType": "minor",
            }
        )
        self.assertTrue(module_dependency["automerge"])

    def test_mise_manager_tracks_workflow_fallbacks_exactly_once(self) -> None:
        manager = next(
            item for item in CONFIG["customManagers"]
            if item.get("depNameTemplate") == "jdx/mise"
        )
        matcher = _python_regex(manager["matchStrings"][0])
        workflows = ROOT / ".github" / "workflows"
        for workflow in workflows.glob("*.yml"):
            self.assertEqual(matcher.findall(workflow.read_text()), [], workflow.name)
        sample = '# renovate: datasource=github-releases depName=jdx/mise\nMISE_VERSION: "2099.1.2"'
        self.assertEqual(matcher.findall(sample), ["2099.1.2"])

    def test_bare_mise_github_tool_pins_stay_bare(self) -> None:
        rules = [rule for rule in CONFIG["packageRules"] if "extractVersion" in rule
                 and rule.get("matchManagers") == ["mise"]]
        self.assertEqual(len(rules), 1)
        extract = _python_regex(rules[0]["extractVersion"])
        self.assertEqual(extract.fullmatch("v2.20.2").group("version"), "2.20.2")
        self.assertEqual(extract.fullmatch("0.10.1").group("version"), "0.10.1")
        self.assertIsNone(extract.fullmatch("nightly"))
        tool = {"manager": "mise", "datasource": "github-releases",
                "depName": "goreleaser/goreleaser", "packageName": "goreleaser/goreleaser",
                "fileName": "image/mise.toml"}
        self.assertTrue(_rule_matches(rules[0], {**tool, "currentValue": "2.20.0"}, {}))
        # A pin written with its tag prefix keeps the prefix
        self.assertFalse(_rule_matches(rules[0], {**tool, "currentValue": "v2.20.0"}, {}))
        for other in ({**tool, "datasource": "github-tags", "currentValue": "2.20.0"},
                      {**tool, "manager": "custom.regex", "currentValue": "2.20.0"}):
            self.assertFalse(_rule_matches(rules[0], other, {}))

    def test_cli_updates_keep_their_groups_and_inherit_automerge(self) -> None:
        for manager, name, current, slug in (
            ("custom.regex", "jdx/mise", "v2026.8.3", "mise-cli"),
            ("github-actions", "jdx/mise", "v2026.8.3", "mise-cli"),
            ("custom.regex", "astral-sh/uv", "0.12.1", "uv-cli"),
        ):
            with self.subTest(manager=manager, name=name):
                resolved = _resolve_dependency({
                    "manager": manager, "depName": name, "packageName": name,
                    "fileName": ".github/workflows/test-gate.yml", "currentVersion": current,
                    "updateType": "patch",
                })
                self.assertEqual(resolved["groupSlug"], slug)
                self.assertTrue(resolved["automerge"])
                self.assertFalse(resolved["draftPR"])
                self.assertFalse(resolved["platformAutomerge"])
                self.assertEqual(resolved["minimumReleaseAge"], "7 days")

    def test_narrower_groups_override_the_general_pin_group(self) -> None:
        fixtures = [
            (
                {
                    "manager": "pep621",
                    "depName": "rubio-cli-kit",
                    "packageName": "rubio-cli-kit",
                    "fileName": "pyproject.toml",
                    "currentVersion": "1.4.0",
                    "updateType": "pin",
                },
                "tool runtime dependencies",
                "tool-runtime-dependencies",
            ),
            (
                {
                    "manager": "github-actions",
                    "depName": "actions/checkout",
                    "packageName": "actions/checkout",
                    "fileName": ".github/workflows/release.yml",
                    "currentVersion": "4.0.0",
                    "updateType": "pin",
                },
                "github-actions",
                "github-actions",
            ),
        ]
        for dependency, expected_group, expected_slug in fixtures:
            with self.subTest(group=expected_group):
                resolved = _resolve_dependency(dependency)
                self.assertEqual(resolved["groupName"], expected_group)
                self.assertEqual(resolved["groupSlug"], expected_slug)

    def test_ungrouped_guards_treat_a_null_group_as_ungrouped(self) -> None:
        guarded = [
            rule for rule in CONFIG["packageRules"]
            if any("groupName" in expression for expression in rule.get("matchJsonata", []))
        ]
        self.assertEqual(len(guarded), 8)
        for rule in guarded:
            with self.subTest(group=rule["groupName"]):
                expected = (
                    UNGROUPED_AUTOMERGE_EXPRESSION
                    if rule.get("matchDatasources") == ["docker"]
                    or rule["matchUpdateTypes"] == ["pin", "pinDigest"]
                    else UNGROUPED_EXPRESSION
                )
                self.assertEqual(rule["matchJsonata"], [expected])

    def test_ungrouped_npm_and_cargo_updates_join_their_rolling_groups(self) -> None:
        cases = [
            ("npm", "package.json", "6.0.0", "stable non-major npm dependencies"),
            ("npm", "package.json", "0.9.0", "pre-1.0 npm dependencies"),
            ("cargo", "Cargo.toml", "2.0.0", "stable non-major cargo dependencies"),
            ("cargo", "Cargo.toml", "0.9.0", "pre-1.0 cargo dependencies"),
        ]
        for manager, file_name, version, group in cases:
            for update_type in ("minor", "patch"):
                with self.subTest(manager=manager, version=version, update_type=update_type):
                    resolved = _resolve_dependency(
                        {
                            "manager": manager,
                            "depName": "example",
                            "packageName": "example",
                            "fileName": file_name,
                            "currentVersion": version,
                            "updateType": update_type,
                        }
                    )
                    self.assertEqual(resolved["groupName"], group)

    def test_existing_narrow_monorepo_groups_are_not_flattened(self) -> None:
        fixtures = [
            {
                "manager": "npm",
                "depName": "@example/core",
                "packageName": "@example/core",
                "fileName": "package.json",
                "currentVersion": "2.0.0",
                "updateType": "patch",
            },
            {
                "manager": "cargo",
                "depName": "example-core",
                "packageName": "example-core",
                "fileName": "Cargo.toml",
                "currentVersion": "2.0.0",
                "updateType": "patch",
            },
            {
                "manager": "pep621",
                "depName": "example-core",
                "packageName": "example-core",
                "fileName": "pyproject.toml",
                "currentVersion": "2.0.0",
                "updateType": "pin",
            },
        ]
        existing_group = [{
            "matchPackageNames": ["@example/core", "example-core"],
            "groupName": "example monorepo",
            "groupSlug": "example-monorepo",
        }]
        for dependency in fixtures:
            with self.subTest(manager=dependency["manager"]):
                resolved = _resolve_dependency(dependency, inherited=existing_group)
                self.assertEqual(resolved["groupName"], "example monorepo")
                self.assertEqual(resolved["groupSlug"], "example-monorepo")
                self.assertTrue(resolved["automerge"])

        pre_one = dict(fixtures[0], currentVersion="v0.9.0")
        resolved_pre_one = _resolve_dependency(pre_one, inherited=existing_group)
        self.assertEqual(resolved_pre_one["groupName"], "example monorepo")
        self.assertTrue(resolved_pre_one["automerge"])
        self.assertFalse(resolved_pre_one["draftPR"])

    def test_mixed_runtime_group_allows_pre_one_minors_and_pins(self) -> None:
        stable_member = _resolve_dependency(
            {
                "manager": "pep621",
                "depName": "rubio-cli-kit",
                "packageName": "rubio-cli-kit",
                "fileName": "pyproject.toml",
                "currentVersion": "1.4.0",
                "updateType": "patch",
            }
        )
        zero_member = _resolve_dependency(
            {
                "manager": "pep621",
                "depName": "typer",
                "packageName": "typer",
                "fileName": "pyproject.toml",
                "currentVersion": "0.16.0",
                "updateType": "minor",
            }
        )
        self.assertEqual(stable_member["groupSlug"], zero_member["groupSlug"])
        self.assertTrue(stable_member["automerge"])
        self.assertTrue(zero_member["automerge"])
        self.assertEqual(zero_member["minimumReleaseAge"], "7 days")

        pin_member = _resolve_dependency(
            {
                "manager": "pep621",
                "depName": "typer",
                "packageName": "typer",
                "fileName": "pyproject.toml",
                "currentVersion": "0.16.0",
                "updateType": "pin",
            }
        )
        self.assertEqual(stable_member["groupSlug"], pin_member["groupSlug"])
        self.assertTrue(pin_member["automerge"])
        self.assertFalse(pin_member["draftPR"])
        self.assertIsNone(pin_member["minimumReleaseAge"])

    def test_update_groups_inherit_automerge(self) -> None:
        for group_name in (
            "pre-1.0 npm dependencies", "pre-1.0 cargo dependencies",
            "pre-1.0 dependency pins", "mise-cli", "uv-cli",
            "stable non-major docker images", "pre-1.0 docker images",
        ):
            with self.subTest(group=group_name):
                self.assertNotIn("automerge", _rule_with_group(group_name))

    def test_runtime_dependencies_cut_releases_without_widening_automerge(self) -> None:
        matches = [
            rule
            for rule in CONFIG["packageRules"]
            if rule.get("semanticCommitType") == "fix"
            and set(rule.get("matchDepNames", [])) == {"rubio-cli-kit", "typer"}
        ]
        self.assertEqual(len(matches), 1)
        release_rule = matches[0]
        self.assertNotIn("matchManagers", release_rule)
        self.assertNotIn("matchPackageNames", release_rule)
        self.assertNotIn("automerge", release_rule)

    def test_runtime_dependency_group_keeps_coupled_updates_solvable(self) -> None:
        group_rule = _rule_with_group("tool runtime dependencies")
        self.assertEqual(
            set(group_rule["matchDepNames"]), {"rubio-cli-kit", "typer"}
        )
        self.assertEqual(
            set(group_rule["matchUpdateTypes"]),
            {"minor", "patch", "pin", "digest"},
        )
        self.assertNotIn("matchCurrentVersion", group_rule)
        self.assertNotIn("automerge", group_rule)
        self.assertNotIn("platformAutomerge", group_rule)
        self.assertNotIn("minimumReleaseAge", group_rule)

    def test_stable_runtime_fast_lane_excludes_zero_x_updates(self) -> None:
        fast_lane = next(
            rule
            for rule in CONFIG["packageRules"]
            if rule.get("description", "").startswith(
                "Stable non-major tool runtime dependencies"
            )
        )
        self.assertEqual(
            set(fast_lane["matchDepNames"]), {"rubio-cli-kit", "typer"}
        )
        self.assertEqual(
            set(fast_lane["matchUpdateTypes"]),
            {"minor", "patch", "pin", "digest"},
        )
        self.assertEqual(fast_lane["matchCurrentVersion"], "!/^v?0/")
        self.assertNotIn("groupName", fast_lane)
        self.assertTrue(fast_lane["automerge"])
        self.assertFalse(fast_lane["platformAutomerge"])
        self.assertNotIn("minimumReleaseAge", fast_lane)

    def test_tool_runtime_pypi_updates_wait_the_uv_release_age(self) -> None:
        # uv projects set exclude-newer to the global age, so a younger PyPI release cannot lock.
        # A pin writes the version uv.lock already resolves, so it skips the soak.
        group_rule = _rule_with_group("tool runtime dependencies")
        for name in group_rule["matchDepNames"]:
            for update in group_rule["matchUpdateTypes"]:
                for current in ("1.2.3", "0.27.1"):
                    with self.subTest(name=name, update=update, current=current):
                        resolved = _resolve_dependency({
                            "manager": "pep621", "datasource": "pypi",
                            "depName": name, "packageName": name,
                            "fileName": "pyproject.toml", "depType": "project.dependencies",
                            "currentVersion": current, "updateType": update,
                        })
                        expected = None if update == "pin" else CONFIG["minimumReleaseAge"]
                        self.assertEqual(resolved["minimumReleaseAge"], expected)

    def test_git_sourced_kit_keeps_the_first_party_fast_lane(self) -> None:
        # Renovate maps a uv git source on github.com to github-tags with the owner path.
        kit = {
            "manager": "pep621", "datasource": "github-tags",
            "depName": "rubio-cli-kit", "packageName": "Rubio-Enterprises/rubio-cli-kit",
            "fileName": "pyproject.toml", "depType": "project.dependencies",
            "currentValue": "v1.2.4", "updateType": "patch",
        }
        typer = {
            "manager": "pep621", "datasource": "pypi",
            "depName": "typer", "packageName": "typer",
            "fileName": "pyproject.toml", "depType": "project.dependencies",
            "currentVersion": "0.27.1", "updateType": "minor",
        }
        resolved_kit = _resolve_dependency(kit)
        resolved_typer = _resolve_dependency(typer)
        self.assertIsNone(resolved_kit["minimumReleaseAge"])
        self.assertTrue(resolved_kit["automerge"])
        self.assertEqual(resolved_typer["minimumReleaseAge"], "7 days")
        self.assertEqual(resolved_kit["groupSlug"], resolved_typer["groupSlug"])

    def test_no_rule_shortens_the_soak_for_resolved_pypi_versions(self) -> None:
        # pin writes the locked version and lock maintenance lets uv choose; both stay in uv's cutoff.
        python_managers = {"pep621", "pip_requirements", "pip_setup", "poetry", "pipenv"}
        non_resolving = {"pin", "lockFileMaintenance"}
        offenders = []
        for rule in CONFIG["packageRules"]:
            if "minimumReleaseAge" not in rule:
                continue
            age = rule["minimumReleaseAge"]
            if age is not None and int(age.split()[0]) >= int(CONFIG["minimumReleaseAge"].split()[0]):
                continue
            if "pypi" not in rule.get("matchDatasources", ["pypi"]):
                continue
            if not python_managers & set(rule.get("matchManagers", python_managers)):
                continue
            if not set(rule.get("matchUpdateTypes", ["minor"])) - non_resolving:
                continue
            offenders.append(rule.get("description", "")[:80])
        self.assertEqual(offenders, [])

    def test_first_party_tool_pin_fast_lane_excludes_zero_x_updates(self) -> None:
        pin_rule = _rule_with_group("first-party tool pins")
        self.assertEqual(
            set(pin_rule["matchUpdateTypes"]),
            {"minor", "patch", "pin", "digest", "pinDigest"},
        )
        self.assertEqual(pin_rule["matchCurrentVersion"], "!/^v?0/")
        self.assertTrue(pin_rule["automerge"])
        self.assertFalse(pin_rule["platformAutomerge"])
        self.assertEqual(pin_rule["minimumReleaseAge"], "0 days")
        self.assertEqual(pin_rule["matchManagers"], ["custom.regex"])
        self.assertEqual(
            pin_rule["matchFileNames"], ["home/.chezmoidata/uv-tools.toml"]
        )
        self.assertEqual(pin_rule["matchPackageNames"], ["/^Rubio-Enterprises\\//"])

        pin_digest_rule = next(
            rule
            for rule in CONFIG["packageRules"]
            if rule.get("pinDigests") is True
        )
        self.assertEqual(pin_digest_rule["matchManagers"], ["custom.regex"])
        self.assertEqual(
            pin_digest_rule["matchFileNames"], ["home/.chezmoidata/uv-tools.toml"]
        )
        self.assertEqual(
            pin_digest_rule["matchPackageNames"], ["/^Rubio-Enterprises\\//"]
        )
        self.assertNotIn("matchUpdateTypes", pin_digest_rule)
        self.assertNotIn("matchCurrentVersion", pin_digest_rule)
        self.assertNotIn("automerge", pin_digest_rule)

    def test_standing_automerge_description_records_closed_gate_gap(self) -> None:
        rule = next(
            rule
            for rule in CONFIG["packageRules"]
            if rule.get("description", "").startswith("Standing automerge")
        )
        description = rule["description"]
        self.assertIn(".github-private`#179", description)
        self.assertIn("lint-hooks / lint-hooks", description)
        self.assertNotIn("required NOWHERE", description)
        self.assertNotIn("Closing it properly", description)

    def test_uv_tools_manager_binds_one_table_and_replaces_only_version(self) -> None:
        managers = [
            manager
            for manager in CONFIG["customManagers"]
            if manager.get("fileMatch") == ["^home/\\.chezmoidata/uv-tools\\.toml$"]
        ]
        self.assertEqual(len(managers), 1)
        manager = managers[0]
        self.assertEqual(manager["matchStringsStrategy"], "recursive")
        self.assertNotIn("pinDigests", manager)
        self.assertEqual(
            manager["autoReplaceStringTemplate"],
            '{{{indentation}}}version = "{{{newDigest}}}"  # {{{newValue}}}',
        )

        table_regex, version_regex = map(_python_regex, manager["matchStrings"])
        table_matches = list(table_regex.finditer(REGISTRY_FIXTURE))
        self.assertEqual(
            [match.group("depName") for match in table_matches],
            ["sha-tool", "tag-tool"],
        )
        self.assertEqual(
            [match.group("packageName") for match in table_matches],
            ["Rubio-Enterprises/sha-tool", "Rubio-Enterprises/tag-tool"],
        )

        expected_values = {"sha-tool": "v1.2.3", "tag-tool": "v2.3.4"}
        for table_match in table_matches:
            dep_name = table_match.group("depName")
            table = table_match.group(0)
            self.assertNotIn("[tools.after]", table)
            version_match = version_regex.search(table)
            self.assertIsNotNone(version_match)
            assert version_match is not None

            current_value = version_match.group("taggedValue") or version_match.group(
                "bareValue"
            )
            self.assertEqual(current_value, expected_values[dep_name])
            if dep_name == "sha-tool":
                self.assertEqual(
                    version_match.group("currentDigest"),
                    "0123456789abcdef0123456789abcdef01234567",
                )
            else:
                self.assertIsNone(version_match.group("currentDigest"))

            replacement = (
                f'{version_match.group("indentation")}version = '
                '"fedcba9876543210fedcba9876543210fedcba98"  # v9.9.9'
            )
            updated = table[: version_match.start()] + replacement + table[version_match.end() :]
            self.assertIn(f"[tools.{dep_name}]", updated)
            self.assertIn(
                f'source = "git+ssh://git@github.com/Rubio-Enterprises/{dep_name}"',
                updated,
            )
            self.assertEqual(
                [line for line in updated.splitlines() if not line.startswith("version")],
                [line for line in table.splitlines() if not line.startswith("version")],
            )

    def test_dockerfile_arg_versions_use_the_shipped_preset(self) -> None:
        # The `# renovate: datasource=... ARG X_VERSION=...` idiom is invisible to
        # the built-in dockerfile manager, which only reads FROM lines. Renovate
        # ships a manager for exactly this shape; prefer it over a hand-rolled
        # regex so the pattern tracks upstream.
        self.assertIn("customManagers:dockerfileVersions", CONFIG["extends"])

    def test_flux_uses_upstream_file_patterns(self) -> None:
        self.assertNotIn("flux", CONFIG)

    def test_retired_image_has_no_custom_claude_manager_or_rule(self) -> None:
        self.assertFalse(any(
            manager.get("depNameTemplate") == CLAUDE_CODE_DEP
            for manager in CONFIG["customManagers"]
        ))
        self.assertFalse(any(
            CLAUDE_CODE_DEP in rule.get("matchPackageNames", [])
            for rule in CONFIG["packageRules"]
        ))

    def test_agent_sandbox_has_no_package_specific_group(self) -> None:
        self.assertFalse(any(
            rule.get("groupName") == "agent-sandbox"
            or set(rule.get("matchPackageNames", [])) & set(AGENT_SANDBOX_DEPS)
            for rule in CONFIG["packageRules"]
        ))


class InheritedReleaseAgeTests(unittest.TestCase):
    """The org's seven days win over the npm age `config:best-practices` brings in."""

    NPM = {
        "repository": "Rubio-Enterprises/mo",
        "manager": "npm",
        "datasource": "npm",
        "depName": "vite",
        "packageName": "vite",
        "fileName": "package.json",
        "currentVersion": "8.4.0",
        "updateType": "patch",
    }

    def _age(self, changes: dict[str, Any], rules: list[dict[str, Any]] | None = None) -> Any:
        dependency = {**self.NPM, **changes}
        if rules is None:
            return _resolve_dependency(dependency, inherited=INHERITED_NPM_AGE_RULES)[
                "minimumReleaseAge"
            ]
        original = CONFIG["packageRules"]
        CONFIG["packageRules"] = rules
        try:
            return _resolve_dependency(dependency, inherited=INHERITED_NPM_AGE_RULES)[
                "minimumReleaseAge"
            ]
        finally:
            CONFIG["packageRules"] = original

    def test_best_practices_brings_in_the_npm_age_rules(self) -> None:
        self.assertIn("config:best-practices", CONFIG["extends"])
        self.assertNotIn("security:minimumReleaseAgeNpm", CONFIG.get("ignorePresets", []))

    def test_npm_version_updates_wait_seven_days(self) -> None:
        # bookmark-scraper#586, mo#473/#474, riveroaks-scraper#400 and todoist-classify#472
        # merged npm releases about 3.3 days old under the inherited rules.
        cases = (
            {"updateType": "patch"},
            {"updateType": "minor"},
            {"updateType": "major"},
            {"updateType": "minor", "isBump": True},
            {"updateType": "lockfileUpdate"},
            {"updateType": "minor", "currentVersion": "0.4.0"},
            {"manager": "mise", "depName": "npm:pnpm", "packageName": "pnpm",
             "fileName": "image/mise.toml"},
            {"depName": "@testing-library/user-event",
             "packageName": "@testing-library/user-event"},
        )
        for changes in cases:
            with self.subTest(changes=changes):
                self.assertEqual(self._age(changes), CONFIG["minimumReleaseAge"])

    def test_without_the_first_rule_npm_waits_three_days_or_not_at_all(self) -> None:
        rest = CONFIG["packageRules"][1:]
        self.assertEqual(self._age({"updateType": "patch"}, rest), "3 days")
        self.assertIsNone(self._age({"updateType": "minor", "isBump": True}, rest))

    def test_npm_exemptions_this_preset_chose_still_apply(self) -> None:
        self.assertIsNone(self._age({"updateType": "pin"}))
        self.assertEqual(self._age({"updateType": "lockFileMaintenance"}), "0 days")

    def test_the_rule_is_first_and_matches_every_package(self) -> None:
        first = CONFIG["packageRules"][0]
        self.assertEqual(set(first) - {"description"}, {"matchPackageNames", "minimumReleaseAge"})
        self.assertEqual(first["matchPackageNames"], ["*"])
        self.assertEqual(first["minimumReleaseAge"], CONFIG["minimumReleaseAge"])
        self.assertIn("security:minimumReleaseAgeNpm", first["description"])

    def test_other_datasources_keep_the_global_age(self) -> None:
        for changes in (
            {"manager": "pep621", "datasource": "pypi", "depName": "httpx",
             "packageName": "httpx", "fileName": "pyproject.toml"},
            {"manager": "cargo", "datasource": "crate", "depName": "serde",
             "packageName": "serde", "fileName": "Cargo.toml"},
        ):
            with self.subTest(changes=changes):
                self.assertEqual(self._age(changes), CONFIG["minimumReleaseAge"])


class FirstPartyReleaseFastLaneTests(unittest.TestCase):
    """Org-published releases skip the third-party soak; look-alikes do not."""

    BASELINE = {
        "manager": "dockerfile",
        "datasource": "docker",
        "depName": "ghcr.io/rubio-enterprises/base",
        "packageName": "ghcr.io/rubio-enterprises/base",
        "fileName": "Dockerfile",
        "repository": "Rubio-Enterprises/todoist-classify",
    }

    def test_own_base_image_major_skips_soak_but_stays_held(self) -> None:
        resolved = _resolve_dependency(
            {**self.BASELINE, "updateType": "major", "currentVersion": "2.0.0"}
        )
        self.assertIsNone(resolved["minimumReleaseAge"])
        self.assertEqual({key: resolved[key] for key in HELD_POSTURE}, HELD_POSTURE)

    def test_own_base_image_patch_skips_soak(self) -> None:
        resolved = _resolve_dependency(
            {**self.BASELINE, "updateType": "patch", "currentVersion": "3.0.0"}
        )
        self.assertIsNone(resolved["minimumReleaseAge"])

    def test_owned_github_sources_skip_soak(self) -> None:
        for datasource, package in (
            ("github-tags", "Rubio-Enterprises/some-action"),
            ("github-releases", "Rubio-Enterprises/rubio-cli-kit"),
            ("git-tags", "https://github.com/Rubio-Enterprises/rubio-cli-kit"),
            ("go", "github.com/Rubio-Enterprises/scaleset"),
        ):
            with self.subTest(datasource=datasource, package=package):
                resolved = _resolve_dependency(
                    {
                        "manager": "custom.regex",
                        "datasource": datasource,
                        "depName": package,
                        "packageName": package,
                        "updateType": "minor",
                        "currentVersion": "1.2.3",
                    }
                )
                self.assertIsNone(resolved["minimumReleaseAge"])

    def test_look_alikes_and_unowned_namespaces_keep_the_soak(self) -> None:
        for datasource, package in (
            # Docker Hub namespace: first-come, not provably the org's.
            ("docker", "rubio-enterprises/base"),
            ("docker", "docker.io/rubio-enterprises/image"),
            # Another registry, and a look-alike GHCR owner.
            ("docker", "ghcr.io/rubio-enterprises-x/image"),
            ("docker", "quay.io/rubio-enterprises/image"),
            # Look-alike GitHub owner, and an owned path on the wrong datasource.
            ("github-tags", "Rubio-Enterprises-x/action"),
            ("npm", "Rubio-Enterprises/thing"),
            ("pypi", "rubio-enterprises"),
        ):
            with self.subTest(datasource=datasource, package=package):
                resolved = _resolve_dependency(
                    {
                        "manager": "custom.regex",
                        "datasource": datasource,
                        "depName": package,
                        "packageName": package,
                        "updateType": "minor",
                        "currentVersion": "1.2.3",
                    }
                )
                self.assertEqual(resolved["minimumReleaseAge"], "7 days")


class UndatedRegistryImageTests(unittest.TestCase):
    """Renovate dates docker tags only on Docker Hub (.github-private#722).

    Images on any other registry pass without the age wait and a person merges
    them; Docker Hub and first-party images keep their behaviour.
    """

    NON_HUB = (
        "ghcr.io/astral-sh/uv",
        "ghcr.io/immich-app/immich-server",
        "lscr.io/linuxserver/grocy",
        "quay.io/keycloak/keycloak",
        "mcr.microsoft.com/playwright/python",
        "cr.agentgateway.dev/agentgateway",
        "registry.example.com:5000/team/image",
        "ghcr.io/rubio-enterprises-x/image",
    )

    @staticmethod
    def _image(name: str, update: str, version: str) -> dict[str, Any]:
        return _resolve_dependency({
            "manager": "docker-compose", "datasource": "docker",
            "depName": name, "packageName": name, "fileName": "compose.yaml",
            "currentVersion": version, "updateType": update,
        })

    def test_other_registries_skip_the_wait_and_need_a_person(self) -> None:
        for name in self.NON_HUB:
            for version in ("2.7.5", "0.8.15"):
                for update in ("minor", "patch", "digest", "pinDigest"):
                    with self.subTest(image=name, version=version, update=update):
                        resolved = self._image(name, update, version)
                        self.assertEqual(resolved["minimumReleaseAgeBehaviour"], "timestamp-optional")
                        # A release that does carry a date still waits its seven days.
                        self.assertEqual(resolved["minimumReleaseAge"], "7 days")
                        self.assertFalse(resolved["automerge"])
                        self.assertFalse(resolved["platformAutomerge"])
                        self.assertIsNone(resolved["groupName"])
                        self.assertIsNone(resolved.get("groupSlug"))
                        self.assertFalse(resolved["draftPR"])
            with self.subTest(image=name, update="major"):
                resolved = self._image(name, "major", "2.7.5")
                self.assertEqual(resolved["minimumReleaseAgeBehaviour"], "timestamp-optional")
                self.assertEqual({key: resolved[key] for key in HELD_POSTURE}, HELD_POSTURE)

    OFFICIAL = ("node", "library/node", "docker.io/library/node", "index.docker.io/library/postgres",
                "registry-1.docker.io/library/redis", "python", "Postgres")
    THIRD_PARTY_HUB = ("index.docker.io/grafana/grafana", "registry-1.docker.io/grafana/loki",
                       "grafana/grafana", "dgtlmoon/sockpuppetbrowser", "docker.io/ollama/ollama",
                       "library-fork/postgres")

    def test_tags_the_central_runner_aged_merge_by_themselves(self) -> None:
        aged = {"prBodyNotes": [RELEASE_AGE_NOTE]}
        for name in self.NON_HUB:
            for version in ("2.7.5", "0.8.15"):
                for update in ("minor", "patch"):
                    with self.subTest(image=name, version=version, update=update):
                        resolved = _resolve_dependency({
                            "manager": "docker-compose", "datasource": "docker",
                            "depName": name, "packageName": name, "fileName": "compose.yaml",
                            "currentVersion": version, "updateType": update,
                        }, aged)
                        self.assertTrue(resolved["automerge"])
                        self.assertFalse(resolved["platformAutomerge"])
                        self.assertFalse(resolved["draftPR"])
                        self.assertEqual(resolved["prPriority"], 0)
                        self.assertEqual(resolved["minimumReleaseAgeBehaviour"],
                                         "timestamp-optional")

    def test_digests_the_central_runner_aged_merge_by_themselves(self) -> None:
        aged = {"prBodyNotes": [RELEASE_AGE_DIGEST_NOTE]}
        for name in self.NON_HUB + self.THIRD_PARTY_HUB:
            for version in ("2.7.5", "0.8.15", "latest"):
                for update in ("digest", "pinDigest"):
                    with self.subTest(image=name, version=version, update=update):
                        resolved = _resolve_dependency({
                            "manager": "docker-compose", "datasource": "docker",
                            "depName": name, "packageName": name, "fileName": "compose.yaml",
                            "currentVersion": version, "updateType": update,
                        }, aged)
                        self.assertTrue(resolved["automerge"])
                        self.assertFalse(resolved["platformAutomerge"])
                        self.assertFalse(resolved["draftPR"])
                        self.assertEqual(resolved["prPriority"], 0)
                        self.assertEqual(resolved["minimumReleaseAgeBehaviour"],
                                         "timestamp-optional")
                        self.assertEqual(resolved["minimumReleaseAge"], "7 days")

    def test_digest_rearm_rule_follows_the_docker_hub_digest_rules(self) -> None:
        rules = CONFIG["packageRules"]
        index = next(i for i, rule in enumerate(rules)
                     if RELEASE_AGE_EXPRESSION in rule.get("matchJsonata", [])
                     and "digest" in rule.get("matchUpdateTypes", []))
        self.assertEqual({key: value for key, value in rules[index].items() if key != "description"}, {
            "matchDatasources": ["docker"],
            "matchUpdateTypes": ["digest", "pinDigest"],
            "matchJsonata": [RELEASE_AGE_EXPRESSION],
            "automerge": True,
        })
        hub_digest_rules = [i for i, rule in enumerate(rules)
                            if rule.get("matchUpdateTypes") == ["digest", "pinDigest"]
                            and "minimumReleaseAgeBehaviour" in rule]
        self.assertEqual(len(hub_digest_rules), 2)
        self.assertGreater(index, max(hub_digest_rules))
        self.assertLess(index, rules.index(next(rule for rule in rules if "prPriority" in rule)))

    def test_the_marker_never_arms_majors_or_other_images(self) -> None:
        for name in self.NON_HUB:
            for note in (RELEASE_AGE_NOTE, RELEASE_AGE_DIGEST_NOTE):
                with self.subTest(image=name, update="major", note=note[:45]):
                    resolved = _resolve_dependency({
                        "manager": "docker-compose", "datasource": "docker", "depName": name,
                        "packageName": name, "fileName": "compose.yaml",
                        "currentVersion": "2.7.5", "updateType": "major",
                    }, {"prBodyNotes": [note]})
                    self.assertEqual({key: resolved[key] for key in HELD_POSTURE}, HELD_POSTURE)
        # Unmarked digests still need a person
        for name in self.NON_HUB + self.THIRD_PARTY_HUB:
            for update in ("digest", "pinDigest"):
                with self.subTest(image=name, update=update):
                    resolved = self._image(name, update, "2.7.5")
                    self.assertFalse(resolved["automerge"])
                    self.assertEqual(resolved["prPriority"], -1)
        aged = {"prBodyNotes": [RELEASE_AGE_NOTE]}
        # A marker on a Docker Hub image changes nothing: those keep their own dates
        python_minor = _resolve_dependency({
            "manager": "docker-compose", "datasource": "docker", "depName": "python",
            "packageName": "python", "fileName": "compose.yaml",
            "currentVersion": "3.14.6", "updateType": "minor",
        }, aged)
        self.assertFalse(python_minor["automerge"])
        # A digest marker on an official or first-party image changes nothing either
        for name, update in (("postgres", "pinDigest"), ("ghcr.io/rubio-enterprises/base", "digest")):
            with self.subTest(image=name, update=update):
                unmarked = self._image(name, update, "3.0.0")
                marked = _resolve_dependency({
                    "manager": "docker-compose", "datasource": "docker", "depName": name,
                    "packageName": name, "fileName": "compose.yaml",
                    "currentVersion": "3.0.0", "updateType": update,
                }, {"prBodyNotes": [RELEASE_AGE_DIGEST_NOTE]})
                self.assertEqual({key: value for key, value in marked.items() if key != "prBodyNotes"},
                                 {key: value for key, value in unmarked.items() if key != "prBodyNotes"})
        # Other notes do not arm it
        for update in ("patch", "digest"):
            with self.subTest(update=update):
                other = _resolve_dependency({
                    "manager": "docker-compose", "datasource": "docker",
                    "depName": "lscr.io/linuxserver/grocy", "packageName": "lscr.io/linuxserver/grocy",
                    "fileName": "compose.yaml", "currentVersion": "4.7.1", "updateType": update,
                }, {"prBodyNotes": ["Release age: written by hand"]})
                self.assertFalse(other["automerge"])

    def test_rearm_rule_mirrors_the_undated_rule_and_sits_right_after_it(self) -> None:
        rules = CONFIG["packageRules"]
        index = next(i for i, rule in enumerate(rules)
                     if RELEASE_AGE_EXPRESSION in rule.get("matchJsonata", []))
        undated, rearm = rules[index - 1], rules[index]
        self.assertEqual(undated.get("minimumReleaseAgeBehaviour"), "timestamp-optional")
        self.assertEqual(rearm["matchPackageNames"], undated["matchPackageNames"])
        self.assertEqual({key: value for key, value in rearm.items()
                          if key not in ("description", "matchPackageNames")}, {
            "matchDatasources": ["docker"],
            "matchUpdateTypes": ["minor", "patch"],
            "matchJsonata": [RELEASE_AGE_EXPRESSION],
            "automerge": True,
        })
        self.assertLess(index, rules.index(next(rule for rule in rules if "prPriority" in rule)))

    def test_docker_hub_tag_updates_stay_dated_and_soaked(self) -> None:
        for name in self.OFFICIAL + self.THIRD_PARTY_HUB:
            for update in ("minor", "patch"):
                if name == "python" and update == "minor":
                    continue
                with self.subTest(image=name, update=update):
                    resolved = self._image(name, update, "24.22.2")
                    self.assertEqual(resolved["minimumReleaseAgeBehaviour"], "timestamp-required")
                    self.assertEqual(resolved["minimumReleaseAge"], "7 days")
                    self.assertTrue(resolved["automerge"])

    def test_official_image_digests_skip_the_missing_date_and_automerge(self) -> None:
        for name in self.OFFICIAL + ("eclipse-temurin",):
            for update in ("digest", "pinDigest"):
                with self.subTest(image=name, update=update):
                    resolved = self._image(name, update, "16.15-alpine")
                    self.assertEqual(resolved["minimumReleaseAgeBehaviour"], "timestamp-optional")
                    self.assertTrue(resolved["automerge"])
                    self.assertFalse(resolved["platformAutomerge"])
                    self.assertFalse(resolved["draftPR"])

    def test_official_image_digests_skip_the_wait_but_pins_and_tags_keep_it(self) -> None:
        # A tag rebuilt more often than weekly re-dates its digest update before it ages
        # (mac-dev-playbook#2099); owner's decision of 2026-12-02.
        for name in self.OFFICIAL + ("eclipse-temurin",):
            with self.subTest(image=name, update="digest"):
                self.assertIsNone(self._image(name, "digest", "21-jdk")["minimumReleaseAge"])
            for update in ("pinDigest", "patch"):
                with self.subTest(image=name, update=update):
                    self.assertEqual(self._image(name, update, "21-jdk")["minimumReleaseAge"], "7 days")
        for name in self.THIRD_PARTY_HUB + self.NON_HUB:
            with self.subTest(image=name, update="digest"):
                self.assertEqual(self._image(name, "digest", "latest")["minimumReleaseAge"], "7 days")

    def test_python_image_digest_skips_the_wait_outside_the_runtime_group(self) -> None:
        resolved = self._image("python", "digest", "3.13-slim")
        self.assertIsNone(resolved["minimumReleaseAge"])
        self.assertEqual(resolved["groupSlug"], "docker-stable-non-major")
        self.assertTrue(resolved["automerge"])

    def test_third_party_hub_digests_skip_the_missing_date_and_need_a_person(self) -> None:
        for name in self.THIRD_PARTY_HUB:
            for update in ("digest", "pinDigest"):
                with self.subTest(image=name, update=update):
                    resolved = self._image(name, update, "latest")
                    self.assertEqual(resolved["minimumReleaseAgeBehaviour"], "timestamp-optional")
                    self.assertFalse(resolved["automerge"])
                    self.assertFalse(resolved["platformAutomerge"])

    def test_hub_digest_rules_leave_other_registries_and_first_party_alone(self) -> None:
        for name in self.NON_HUB:
            with self.subTest(image=name):
                self.assertFalse(self._image(name, "digest", "2.7.5")["automerge"])
        first_party = self._image("ghcr.io/rubio-enterprises/base", "digest", "3.0.0")
        self.assertEqual(first_party["minimumReleaseAgeBehaviour"], "timestamp-required")
        self.assertTrue(first_party["automerge"])

    def test_docker_hub_majors_are_drafts_and_pre_one_digests_follow_image_policy(self) -> None:
        for name, automerge in (("postgres", True), ("grafana/grafana", False)):
            with self.subTest(image=name, update="major"):
                major = self._image(name, "major", "16.15.0")
                self.assertEqual({key: major[key] for key in HELD_POSTURE}, HELD_POSTURE)
            for update in ("digest", "pinDigest"):
                with self.subTest(image=name, update=update):
                    pre_one = self._image(name, update, "0.9.1")
                    self.assertEqual(pre_one["automerge"], automerge)
                    self.assertFalse(pre_one["draftPR"])
                    self.assertEqual(pre_one["minimumReleaseAgeBehaviour"], "timestamp-optional")

    def test_docker_hub_python_minor_keeps_its_hold(self) -> None:
        python_minor = self._image("python", "minor", "3.14.6")
        self.assertEqual(python_minor["minimumReleaseAgeBehaviour"], "timestamp-required")
        self.assertEqual(python_minor["groupSlug"], "python-runtime")
        self.assertFalse(python_minor["automerge"])
        self.assertTrue(self._image("node", "minor", "24.18.0")["automerge"])

    def test_first_party_images_keep_their_fast_lane(self) -> None:
        for name in ("ghcr.io/rubio-enterprises/base", "ghcr.io/Rubio-Enterprises/runner",
                     "ghcr.io/rubio-enterprises/standards"):
            for update in ("minor", "patch", "digest", "pinDigest"):
                with self.subTest(image=name, update=update):
                    resolved = self._image(name, update, "3.0.0")
                    self.assertEqual(resolved["minimumReleaseAgeBehaviour"], "timestamp-required")
                    self.assertIsNone(resolved["minimumReleaseAge"])
                    self.assertTrue(resolved["automerge"])
            with self.subTest(image=name, update="major"):
                resolved = self._image(name, "major", "3.0.0")
                self.assertEqual({key: resolved[key] for key in HELD_POSTURE}, HELD_POSTURE)

    def test_rule_disarms_both_automerge_rules_and_precedes_the_held_rule(self) -> None:
        rules = CONFIG["packageRules"]
        index = next(i for i, rule in enumerate(rules) if "minimumReleaseAgeBehaviour" in rule)
        automerge_rules = [
            i for i, rule in enumerate(rules)
            if rule.get("automerge") is True and "matchCurrentVersion" in rule and "matchManagers" not in rule
            and "matchDepNames" not in rule
        ]
        self.assertEqual(len(automerge_rules), 2)
        self.assertGreater(index, max(automerge_rules))
        # Other registries, the release-age re-arm, the Docker Hub digest pair, the official
        # digest age exemption, the release-age digest re-arm, the two pin groups, the two
        # docker image groups, the Update column, the native auto-merge canary, the
        # person-merge priority, the held rule.
        self.assertEqual(index, len(rules) - 14)
        self.assertEqual(rules[index + 1]["matchJsonata"], [RELEASE_AGE_EXPRESSION])
        self.assertEqual(rules[index + 5]["matchJsonata"], [RELEASE_AGE_EXPRESSION])
        hub, official, no_wait = rules[index + 2], rules[index + 3], rules[index + 4]
        self.assertFalse(hub["automerge"])
        self.assertTrue(official["automerge"])
        self.assertEqual(hub["matchUpdateTypes"], ["digest", "pinDigest"])
        self.assertEqual(official["matchUpdateTypes"], ["digest", "pinDigest"])
        self.assertEqual(
            {key: value for key, value in no_wait.items() if key != "description"},
            {
                "matchDatasources": ["docker"],
                "matchUpdateTypes": ["digest"],
                "matchPackageNames": official["matchPackageNames"],
                "minimumReleaseAge": None,
            },
        )
        self.assertNotIn("groupName", rules[index])
        self.assertNotIn("minimumReleaseAge", rules[index])


class PersonMergePriorityTests(unittest.TestCase):
    """Updates that wait for a person get pull request slots after those that merge by themselves.

    Renovate 44.262.1 sorts a repository's branches by prPriority first and creates them in that
    order within the concurrency and hourly limits (workers/repository/process/sort.ts).
    """

    @staticmethod
    def _rule() -> dict[str, Any]:
        rules = [rule for rule in CONFIG["packageRules"] if "prPriority" in rule]
        if len(rules) != 1:
            raise AssertionError(f"expected one prPriority rule, found {len(rules)}")
        return rules[0]

    @staticmethod
    def _docker(name: str, update: str, version: str) -> dict[str, str]:
        return {
            "manager": "docker-compose", "datasource": "docker", "depName": name,
            "packageName": name, "fileName": "compose.yaml", "currentVersion": version,
            "updateType": update,
        }

    def test_rule_only_lowers_priority_and_sits_before_the_held_rule(self) -> None:
        rules = CONFIG["packageRules"]
        rule = self._rule()
        self.assertIs(rule, rules[-2])
        self.assertEqual(
            {key: value for key, value in rule.items() if key != "description"},
            {
                "matchUpdateTypes": NON_MAJOR_UPDATES,
                "matchJsonata": [WAITS_FOR_PERSON_EXPRESSION],
                "prPriority": -1,
            },
        )
        # The update types the standing and pre-1.0 automerge rules arm; majors are excluded.
        standing = next(
            rule for rule in rules
            if rule.get("description", "").startswith("Standing automerge")
        )
        self.assertEqual(rule["matchUpdateTypes"], standing["matchUpdateTypes"])

    def test_updates_that_wait_for_a_person_sort_last(self) -> None:
        cases = {
            "other registry tag": self._docker("ghcr.io/aquasecurity/trivy", "minor", "0.76.2"),
            "other registry digest": self._docker("lscr.io/linuxserver/grocy", "digest", "4.7.1"),
            "other registry pin": self._docker(
                "mcr.microsoft.com/dotnet/sdk", "pinDigest", "10.0"
            ),
            "third-party Docker Hub digest": self._docker("ollama/ollama", "digest", "latest"),
            "Python feature version on Docker Hub": self._docker("python", "minor", "3.14.6"),
            "Python feature version in mise": {
                "manager": "mise", "depName": "python", "packageName": "python",
                "fileName": "image/mise.toml", "currentVersion": "3.14.6", "updateType": "minor",
            },
            "Go feature version": {
                "manager": "gomod", "depName": "go", "packageName": "go", "depType": "golang",
                "fileName": "go.mod", "datasource": "golang-version",
                "currentVersion": "1.26.3", "updateType": "minor",
            },
        }
        for name, dependency in cases.items():
            with self.subTest(name):
                resolved = _resolve_dependency(dependency)
                self.assertFalse(resolved["automerge"])
                self.assertFalse(resolved["draftPR"])
                self.assertEqual(resolved["prPriority"], -1)

    def test_updates_that_merge_by_themselves_keep_the_default_priority(self) -> None:
        cases = {
            "npm patch": {
                "manager": "npm", "depName": "vite", "packageName": "vite",
                "fileName": "package.json", "currentVersion": "8.1.0", "updateType": "patch",
            },
            "pre-1.0 npm minor": {
                "manager": "npm", "depName": "tsx", "packageName": "tsx",
                "fileName": "package.json", "currentVersion": "0.4.1", "updateType": "minor",
            },
            "Python patch in mise": {
                "manager": "mise", "depName": "python", "packageName": "python",
                "fileName": "image/mise.toml", "currentVersion": "3.15.1", "updateType": "patch",
            },
            "Docker Hub tag": self._docker("grafana/grafana", "minor", "12.1.0"),
            "Docker Official Image digest": self._docker("node", "digest", "24.22.2"),
            "first-party image": self._docker("ghcr.io/rubio-enterprises/base", "digest", "3.0.0"),
        }
        for name, dependency in cases.items():
            with self.subTest(name):
                resolved = _resolve_dependency(dependency)
                self.assertTrue(resolved["automerge"])
                self.assertEqual(resolved["prPriority"], 0)

    def test_majors_keep_their_held_posture_and_the_default_priority(self) -> None:
        for dependency in (
            self._docker("ghcr.io/aquasecurity/trivy", "major", "0.76.2"),
            self._docker("postgres", "major", "16.15.0"),
        ):
            with self.subTest(dependency["depName"]):
                resolved = _resolve_dependency(dependency)
                self.assertEqual({key: resolved[key] for key in HELD_POSTURE}, HELD_POSTURE)
                self.assertEqual(resolved["prPriority"], 0)

    def test_a_repository_hold_needs_its_own_copy_of_the_rule(self) -> None:
        # A repository's own rules apply after the preset, so this rule saw automerge on.
        dependency = {
            "manager": "custom.regex", "datasource": "github-releases",
            "depName": "moby/buildkit", "packageName": "moby/buildkit",
            "fileName": "cue/incus/services_build_service.cue",
            "currentVersion": "0.29.0", "updateType": "minor",
        }
        resolved = _resolve_dependency(dependency)
        self.assertTrue(resolved["automerge"])
        self.assertEqual(resolved["prPriority"], 0)
        # The same rule repeated after the repository's hold matches.
        held = {**resolved, "automerge": False}
        self.assertTrue(_rule_matches(self._rule(), dependency, held))


class DockerImageGroupTests(unittest.TestCase):
    """Docker image updates that merge by themselves share one rolling PR per repository.

    Renovate automerges a branch only when every upgrade in it has automerge on
    (workers/repository/updates/generate.ts in 45.1.0), so a held image must never join.
    """

    STABLE = ("stable non-major docker images", "docker-stable-non-major")
    PRE_ONE = ("pre-1.0 docker images", "docker-pre-1-0")
    AGED = {"prBodyNotes": [RELEASE_AGE_NOTE]}
    AGED_DIGEST = {"prBodyNotes": [RELEASE_AGE_DIGEST_NOTE]}

    @staticmethod
    def _image(
        name: str, update: str, version: str, initial: dict[str, Any] | None = None,
        manager: str = "docker-compose", current_value: str | None = None,
    ) -> dict[str, Any]:
        dependency = {
            "manager": manager, "datasource": "docker", "depName": name,
            "packageName": name, "fileName": "compose.yaml", "currentVersion": version,
            "updateType": update,
        }
        if current_value is not None:
            dependency["currentValue"] = current_value
        return _resolve_dependency(dependency, initial)

    def _assert_group(self, resolved: dict[str, Any], group: tuple[str, str]) -> None:
        self.assertEqual((resolved["groupName"], resolved.get("groupSlug")), group)
        self.assertTrue(resolved["automerge"])
        self.assertFalse(resolved["platformAutomerge"])
        self.assertFalse(resolved["draftPR"])
        self.assertEqual(resolved["prPriority"], 0)

    def _assert_not_in_a_docker_group(self, resolved: dict[str, Any]) -> None:
        self.assertNotIn(
            (resolved["groupName"], resolved.get("groupSlug")), (self.STABLE, self.PRE_ONE)
        )

    def test_stable_images_that_merge_by_themselves_share_one_group(self) -> None:
        cases = {
            "Docker Hub tag": ("grafana/grafana", "12.1.0", ("minor", "patch"), None),
            "Docker Official Image tag": ("postgres", "16.15-alpine", ("minor", "patch"), None),
            "Docker Official Image digest": ("redis", "8.2-alpine", ("digest",), None),
            "untagged official digest": ("busybox", "latest", ("digest",), None),
            "first-party image": (
                "ghcr.io/rubio-enterprises/karakeep", "1.4.0", ("minor", "patch", "digest"), None,
            ),
            "aged tag on another registry": (
                "ghcr.io/home-assistant/home-assistant", "2026.11.2", ("minor", "patch"),
                self.AGED,
            ),
            "aged digest on another registry": (
                "lscr.io/linuxserver/grocy", "4.7.1", ("digest",), self.AGED_DIGEST,
            ),
            "aged third-party Docker Hub digest": (
                "dgtlmoon/sockpuppetbrowser", "latest", ("digest",), self.AGED_DIGEST,
            ),
        }
        for name, (image, version, updates, initial) in cases.items():
            for update in updates:
                with self.subTest(name, update=update):
                    self._assert_group(self._image(image, update, version, initial), self.STABLE)

    def test_pre_one_images_share_a_separate_group(self) -> None:
        cases = {
            "Docker Hub tag": ("prom/alertmanager", "0.35.0", ("minor", "patch"), None),
            "v-prefixed Docker Hub tag": ("example/tool", "v0.9.1", ("minor", "patch"), None),
            "first-party image": (
                "ghcr.io/rubio-enterprises/issue-triage", "0.3.5", ("patch", "digest"), None,
            ),
            "aged tag on another registry": (
                "ghcr.io/0xerr0r/blocky", "0.36.0", ("minor", "patch"), self.AGED,
            ),
        }
        for name, (image, version, updates, initial) in cases.items():
            for update in updates:
                with self.subTest(name, update=update):
                    self._assert_group(self._image(image, update, version, initial), self.PRE_ONE)
        self.assertNotEqual(self.STABLE[1], self.PRE_ONE[1])

    def test_held_images_never_join_a_group(self) -> None:
        cases = {
            "unaged tag on another registry": ("ghcr.io/aquasecurity/trivy", "minor", "1.2.0", None),
            "unaged pre-1.0 tag on another registry": (
                "ghcr.io/astral-sh/uv", "patch", "0.13.12", None,
            ),
            "unaged digest on another registry": (
                "lscr.io/linuxserver/grocy", "digest", "4.7.1", None,
            ),
            "third-party Docker Hub digest": ("dgtlmoon/sockpuppetbrowser", "digest", "latest", None),
            "pre-1.0 third-party Docker Hub digest": ("grafana/grafana", "digest", "0.9.1", None),
        }
        for name, (image, update, version, initial) in cases.items():
            with self.subTest(name):
                resolved = self._image(image, update, version, initial)
                self.assertFalse(resolved["automerge"])
                self.assertEqual(resolved["prPriority"], -1)
                self.assertIsNone(resolved["groupName"])

    def test_python_minor_stays_held_in_the_python_runtime_group(self) -> None:
        for name in ("python", "docker.io/library/python"):
            with self.subTest(name):
                resolved = self._image(name, "minor", "3.14.7-slim")
                self.assertFalse(resolved["automerge"])
                self.assertEqual(resolved["groupSlug"], "python-runtime")
                self.assertEqual(resolved["prPriority"], -1)
        # Its digest changes no Python version, so it joins the image group instead
        self.assertEqual(
            self._image("python", "digest", "3.13-slim")["groupSlug"], "docker-stable-non-major"
        )

    def test_majors_stay_held_drafts_outside_the_groups(self) -> None:
        for image, version, initial in (
            ("postgres", "16.15-alpine", None),
            ("grafana/grafana", "12.1.0", None),
            ("ghcr.io/rubio-enterprises/grocery-cli", "2.4.0", None),
            ("ghcr.io/home-assistant/home-assistant", "2026.11.2", self.AGED),
            ("prom/alertmanager", "0.35.0", None),
        ):
            with self.subTest(image):
                resolved = self._image(image, "major", version, initial)
                self.assertEqual({key: resolved[key] for key in HELD_POSTURE}, HELD_POSTURE)
                self._assert_not_in_a_docker_group(resolved)

    def test_narrower_groups_keep_their_images(self) -> None:
        base = self._image(
            "ghcr.io/rubio-enterprises/base", "digest", "main", manager="dockerfile",
            current_value="main",
        )
        self.assertEqual(base["groupSlug"], "standards-base-and-runner")
        service = self._image("postgres", "patch", "16.15", manager="github-actions")
        self.assertEqual(service["groupSlug"], "github-actions")
        earlier_group = self._image(
            "temporalio/server", "patch", "1.29.1",
            {"groupName": "temporal", "groupSlug": "temporal"},
        )
        self.assertEqual(earlier_group["groupSlug"], "temporal")

    def test_groups_sit_after_every_image_automerge_rule_and_before_priority(self) -> None:
        rules = CONFIG["packageRules"]
        groups = [
            i for i, rule in enumerate(rules)
            if rule.get("matchJsonata") == [UNGROUPED_AUTOMERGE_EXPRESSION]
            and rule.get("matchDatasources") == ["docker"]
        ]
        self.assertEqual([rules[i]["groupName"] for i in groups], [self.STABLE[0], self.PRE_ONE[0]])
        self.assertEqual(groups[1], groups[0] + 1)
        for i in groups:
            rule = rules[i]
            self.assertEqual(rule["matchDatasources"], ["docker"])
            self.assertEqual(rule["matchUpdateTypes"], ["minor", "patch", "digest"])
            self.assertNotIn("automerge", rule)
        self.assertEqual(rules[groups[0]]["matchCurrentVersion"], "!/^v?0/")
        self.assertEqual(rules[groups[1]]["matchCurrentVersion"], "/^v?0/")
        # Every rule that sets automerge for a docker image, or for every update, comes first,
        # except the held rule, which no grouped update type reaches.
        for i, rule in enumerate(rules):
            if "automerge" not in rule or i < groups[0]:
                continue
            with self.subTest(rule=i):
                self.assertEqual(rule["matchUpdateTypes"], ["major"])
        # Only the Update column and the native auto-merge canary, which set no automerge or
        # group, sit between the groups and the person-merge priority rule.
        between = rules[groups[1] + 1 : rules.index(PersonMergePriorityTests._rule())]
        self.assertEqual(
            [sorted(set(rule) - {"description"}) for rule in between],
            [
                ["matchDatasources", "matchUpdateTypes", "prBodyColumns"],
                ["matchRepositories", "platformAutomerge"],
            ],
        )

    def test_a_repository_hold_must_also_clear_the_group(self) -> None:
        # A repository's own rules apply after this preset, which groups the update while its
        # automerge is still on, so a repository hold alone would hold the whole group.
        dependency = {
            "manager": "custom.regex", "datasource": "docker",
            "depName": "ghcr.io/aquasecurity/trivy", "packageName": "ghcr.io/aquasecurity/trivy",
            "fileName": "cue/mac/images_catalog.cue", "currentVersion": "1.2.0",
            "updateType": "minor",
        }
        resolved = _resolve_dependency(dependency, self.AGED)
        self._assert_group(resolved, self.STABLE)
        # Had the hold come first, the guard would have kept the update out.
        group = _rule_with_group(self.STABLE[0])
        held = {**resolved, "automerge": False, "groupName": None}
        self.assertFalse(_rule_matches(group, dependency, held))


class PinGroupTests(unittest.TestCase):
    """Pin and pinDigest updates that merge by themselves share a stable or a pre-1.0 branch.

    Renovate 45.1.0 merges its own `pin` and `pinDigest` defaults, which name Pin Dependencies,
    between its two passes of packageRules (workers/repository/updates/flatten.ts). Until the
    preset cleared that default group, every pin shared one branch and one held member held it
    (opentabs#13, karakeep#666, scopeweaver#23).
    """

    STABLE = ("stable dependency pins", "stable-dependency-pins")
    PRE_ONE = ("pre-1.0 dependency pins", "pre-1-0-dependency-pins")
    AGED_DIGEST = {"prBodyNotes": [RELEASE_AGE_DIGEST_NOTE]}

    @staticmethod
    def _npm_pin(name: str, version: str) -> dict[str, str]:
        return {
            "manager": "npm", "datasource": "npm", "depName": name, "packageName": name,
            "fileName": "package.json", "depType": "devDependencies",
            "currentVersion": version, "updateType": "pin",
        }

    @staticmethod
    def _image_pin(name: str, version: str) -> dict[str, str]:
        return {
            "manager": "docker-compose", "datasource": "docker", "depName": name,
            "packageName": name, "fileName": "compose.yaml", "currentVersion": version,
            "updateType": "pinDigest",
        }

    def test_renovate_pin_dependencies_group_is_cleared(self) -> None:
        self.assertEqual(CONFIG["pin"], {"groupName": None, "groupSlug": None})
        self.assertEqual(CONFIG["pinDigest"], {"groupName": None, "groupSlug": None})
        # Without the two objects Renovate's group wins over every guarded pin rule
        without = {key: value for key, value in CONFIG.items() if key not in ("pin", "pinDigest")}
        for dependency in (
            self._npm_pin("@babel/core", "7.29.7"),
            self._npm_pin("esbuild", "0.28.1"),
            self._image_pin("golang", "1.26-alpine"),
            self._image_pin("ollama/ollama", "latest"),
        ):
            with self.subTest(dependency["depName"]):
                self.assertEqual(
                    _resolve_dependency(dependency, config=without)["groupName"], "Pin Dependencies"
                )
                self.assertNotEqual(_resolve_dependency(dependency)["groupName"], "Pin Dependencies")

    def test_pins_that_merge_by_themselves_share_a_branch(self) -> None:
        cases = {
            "stable npm pin": (self._npm_pin("@babel/core", "7.29.7"), None, self.STABLE),
            "pre-1.0 npm pin": (self._npm_pin("esbuild", "0.28.1"), None, self.PRE_ONE),
            "v-prefixed pre-1.0 pin": (self._npm_pin("example", "v0.3.1"), None, self.PRE_ONE),
            "stable pep621 pin": (
                {**self._npm_pin("pytest", "9.2.0"), "manager": "pep621", "datasource": "pypi",
                 "fileName": "pyproject.toml", "depType": "dependency-groups"}, None, self.STABLE,
            ),
            "Docker Official Image pinDigest": (self._image_pin("golang", "1.26-alpine"), None, self.STABLE),
            "first-party image pinDigest": (
                self._image_pin("ghcr.io/rubio-enterprises/karakeep", "1.4.0"), None, self.STABLE,
            ),
            "aged third-party pinDigest": (
                self._image_pin("getmeili/meilisearch", "v1.20"), self.AGED_DIGEST, self.STABLE,
            ),
            "aged pre-1.0 pinDigest on another registry": (
                self._image_pin("ghcr.io/0xerr0r/blocky", "0.36.0"), self.AGED_DIGEST, self.PRE_ONE,
            ),
        }
        for name, (dependency, initial, group) in cases.items():
            with self.subTest(name):
                resolved = _resolve_dependency(dependency, initial)
                self.assertEqual((resolved["groupName"], resolved["groupSlug"]), group)
                self.assertTrue(resolved["automerge"])
                self.assertFalse(resolved["platformAutomerge"])
                self.assertFalse(resolved["draftPR"])
                self.assertEqual(resolved["prPriority"], 0)

    def test_pins_that_wait_for_a_person_keep_their_own_branch(self) -> None:
        # The held members of opentabs#13, karakeep#666 and scopeweaver#23
        for image, version in (
            ("dockurr/windows", "latest"), ("getmeili/meilisearch", "v1.20"),
            ("ghcr.io/copilotkit/aimock", "latest"), ("zenika/alpine-chrome", "124"),
            ("ollama/ollama", "latest"),
        ):
            with self.subTest(image):
                resolved = _resolve_dependency(self._image_pin(image, version))
                self.assertFalse(resolved["automerge"])
                self.assertIsNone(resolved["groupName"])
                self.assertIsNone(resolved["groupSlug"])
                self.assertEqual(resolved["prPriority"], -1)
        # A pin the rules above leave to a person cannot join either group
        held = {"groupName": None, "automerge": False}
        for group in (self.STABLE, self.PRE_ONE):
            with self.subTest(group=group[0]):
                rule = _rule_with_group(group[0])
                for dependency in (self._npm_pin("example", "1.2.3"), self._npm_pin("example", "0.2.3")):
                    self.assertFalse(_rule_matches(rule, dependency, held))

    def test_narrower_groups_keep_their_pins(self) -> None:
        cases = {
            "github-actions": {
                "manager": "github-actions", "datasource": "github-tags",
                "depName": "actions/checkout", "packageName": "actions/checkout",
                "fileName": ".github/workflows/test.yml", "currentVersion": "v4.2.0",
                "updateType": "pinDigest",
            },
            "tool runtime dependencies": {
                "manager": "pep621", "datasource": "pypi", "depName": "rubio-cli-kit",
                "packageName": "rubio-cli-kit", "fileName": "pyproject.toml",
                "currentVersion": "1.4.0", "updateType": "pin",
            },
            "first-party tool pins": {
                "manager": "custom.regex", "datasource": "github-tags",
                "depName": "org-ops", "packageName": "Rubio-Enterprises/org-ops",
                "fileName": "home/.chezmoidata/uv-tools.toml", "currentVersion": "v1.2.3",
                "updateType": "pinDigest",
            },
            "standards base and runner images": {
                "manager": "dockerfile", "datasource": "docker",
                "depName": "ghcr.io/rubio-enterprises/base",
                "packageName": "ghcr.io/rubio-enterprises/base", "fileName": "Dockerfile",
                "currentValue": "main", "currentVersion": "main", "updateType": "pinDigest",
            },
            "earendil-works packages": self._npm_pin("@earendil-works/pi-ai", "0.99.2"),
        }
        for group, dependency in cases.items():
            with self.subTest(group):
                self.assertEqual(_resolve_dependency(dependency)["groupName"], group)

    def test_pin_groups_sit_after_every_automerge_rule_and_before_the_image_groups(self) -> None:
        rules = CONFIG["packageRules"]
        stable = rules.index(_rule_with_group(self.STABLE[0]))
        self.assertIs(rules[stable + 1], _rule_with_group(self.PRE_ONE[0]))
        self.assertIs(rules[stable + 2], _rule_with_group(DockerImageGroupTests.STABLE[0]))
        for index, (current, (name, slug), topic) in enumerate((
            ("!/^v?0/", self.STABLE, "stable dependencies"),
            ("/^v?0/", self.PRE_ONE, "pre-1.0 dependencies"),
        )):
            with self.subTest(group=name):
                self.assertEqual(
                    {key: value for key, value in rules[stable + index].items() if key != "description"},
                    {
                        "matchUpdateTypes": ["pin", "pinDigest"],
                        "matchCurrentVersion": current,
                        "matchJsonata": [UNGROUPED_AUTOMERGE_EXPRESSION],
                        "groupName": name,
                        "groupSlug": slug,
                        # Renovate's pin default titles every pin group "pin dependencies"
                        "group": {"commitMessageTopic": topic},
                    },
                )
        # Only the held rule, which no pin reaches, sets automerge after them
        for index, rule in enumerate(rules[stable:], stable):
            if "automerge" in rule:
                with self.subTest(rule=index):
                    self.assertEqual(rule["matchUpdateTypes"], ["major"])


class PythonRuntimeGroupTests(unittest.TestCase):
    """The python runtime group couples Python versions; digests merge with the other images."""

    # mac-dev-playbook holds its Sandbox Image Dockerfiles for a person and clears the image
    # groups for what it holds (mac-dev-playbook#2197)
    REPOSITORY_RULES = [
        {"matchFileNames": ["docker/opensandbox-mcp/Dockerfile"], "automerge": False},
        {
            "matchDatasources": ["docker"],
            "matchJsonata": [
                "automerge = false and groupName in "
                "['stable non-major docker images', 'pre-1.0 docker images']"
            ],
            "groupName": None, "groupSlug": None,
        },
    ]

    @staticmethod
    def _python(update: str, version: str, file_name: str = "cue/mac/images_catalog.cue") -> dict[str, str]:
        return {
            "manager": "custom.regex", "datasource": "docker", "depName": "python",
            "packageName": "python", "fileName": file_name, "currentVersion": version,
            "updateType": update,
        }

    def test_a_held_python_digest_no_longer_holds_the_runtime_group(self) -> None:
        held = self._python("digest", "3.13-slim", "docker/opensandbox-mcp/Dockerfile")
        resolved = _resolve_dependency(held, repository_rules=self.REPOSITORY_RULES)
        self.assertFalse(resolved["automerge"])
        self.assertIsNone(resolved["groupName"])
        other = _resolve_dependency(
            self._python("digest", "3.15.2-alpine"), repository_rules=self.REPOSITORY_RULES
        )
        self.assertEqual(other["groupSlug"], "docker-stable-non-major")
        self.assertTrue(other["automerge"])
        # Version updates keep their group and their automerge
        for dependency in (
            self._python("patch", "3.15.2-alpine"),
            {"manager": "mise", "datasource": "github-tags", "depName": "python",
             "packageName": "python/cpython", "fileName": "image/mise.toml",
             "currentVersion": "3.15.2", "updateType": "patch"},
        ):
            with self.subTest(dependency["manager"]):
                resolved = _resolve_dependency(dependency, repository_rules=self.REPOSITORY_RULES)
                self.assertEqual(resolved["groupSlug"], "python-runtime")
                self.assertTrue(resolved["automerge"])

    def test_the_runtime_group_took_the_held_digest_before(self) -> None:
        rule = next(
            rule for rule in CONFIG["packageRules"]
            if rule.get("groupName") == "python runtime" and rule.get("matchDatasources") == ["docker"]
        )
        self.assertEqual(rule["matchUpdateTypes"], ["major", "minor", "patch"])
        before = json.loads(json.dumps(CONFIG))
        for old in before["packageRules"]:
            if old == rule:
                del old["matchUpdateTypes"]
        held = self._python("digest", "3.13-slim", "docker/opensandbox-mcp/Dockerfile")
        resolved = _resolve_dependency(held, config=before, repository_rules=self.REPOSITORY_RULES)
        self.assertEqual(resolved["groupSlug"], "python-runtime")
        self.assertFalse(resolved["automerge"])


class RepositoryGroupExitTests(unittest.TestCase):
    """README.md documents the rule that takes one failing image out of the preset's groups."""

    @staticmethod
    def _documented_rule() -> dict[str, Any]:
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        rules = [
            json.loads(block) for block in re.findall(r"```json\n(.*?)\n```", readme, re.S)
            if '"groupName": null' in block
        ]
        if len(rules) != 1:
            raise AssertionError(f"expected one documented group exit rule, found {len(rules)}")
        return rules[0]

    @staticmethod
    def _image(name: str, update: str, version: str) -> dict[str, str]:
        return {
            "manager": "docker-compose", "datasource": "docker", "depName": name,
            "packageName": name, "fileName": "compose.yaml", "currentVersion": version,
            "updateType": update,
        }

    def test_rule_names_every_group_an_image_update_can_join(self) -> None:
        rule = self._documented_rule()
        self.assertEqual(rule["matchDatasources"], ["docker"])
        self.assertEqual(len(rule["matchPackageNames"]), 1)
        self.assertIsNone(rule["groupName"])
        self.assertIsNone(rule["groupSlug"])
        self.assertEqual(len(rule["matchJsonata"]), 1)
        match = GROUP_IN_EXPRESSION.match(rule["matchJsonata"][0])
        self.assertIsNotNone(match)
        self.assertIsNone(match.group("held"))
        self.assertEqual(
            set(re.findall(r"'([^']*)'", match.group("names"))),
            {
                rule["groupName"] for rule in CONFIG["packageRules"]
                if rule.get("matchJsonata") == [UNGROUPED_AUTOMERGE_EXPRESSION]
            },
        )

    def test_rule_takes_only_the_named_image_out(self) -> None:
        rule = self._documented_rule()
        image = rule["matchPackageNames"][0]
        # A third-party digest merges by itself once the central runner aged it
        aged = {"prBodyNotes": [RELEASE_AGE_DIGEST_NOTE]}
        for update, version in (("patch", "9.1.2-alpine"), ("digest", "9.1-alpine"), ("pinDigest", "9.1-alpine")):
            with self.subTest(update=update):
                grouped = _resolve_dependency(self._image(image, update, version), aged)
                self.assertIsNotNone(grouped["groupName"])
                resolved = _resolve_dependency(
                    self._image(image, update, version), aged, repository_rules=[rule]
                )
                self.assertIsNone(resolved["groupName"])
                self.assertIsNone(resolved["groupSlug"])
                # It keeps its own posture on its own branch
                self.assertTrue(resolved["automerge"])
        # Other images stay grouped, and a narrower group keeps its member
        other = _resolve_dependency(self._image("postgres", "patch", "16.15-alpine"), repository_rules=[rule])
        self.assertEqual(other["groupSlug"], "docker-stable-non-major")
        python = {**rule, "matchPackageNames": ["python"]}
        runtime = _resolve_dependency(self._image("python", "patch", "3.15.2-alpine"), repository_rules=[python])
        self.assertEqual(runtime["groupSlug"], "python-runtime")


class MiseOwnedToolTests(unittest.TestCase):
    def test_manifest_copies_are_frozen_but_regex_floor_and_schema_are_live(self) -> None:
        cases = [
            ("npm", "npm", "@biomejs/biome", "package.json", False),
            ("npm", "npm", "@biomejs/biome", "app/package.json", False),
            ("pep621", "pypi", "ruff", "pyproject.toml", False),
            ("pip_requirements", "pypi", "ruff", "requirements-dev.txt", False),
            ("poetry", "pypi", "ruff", "pyproject.toml", False),
            ("custom.regex", "npm", "@biomejs/biome", "template/.mise.toml.jinja", True),
            ("custom.regex", "npm", "@biomejs/biome", "template/biome.json.fragment.jinja", True),
            ("custom.regex", "pypi", "ruff", "template/.mise.toml.jinja", True),
            ("pep621", "pypi", "pytest", "pyproject.toml", True),
        ]
        for manager, datasource, package, filename, enabled in cases:
            for repo in ("native-example", "extended-fork-example", "standards"):
                with self.subTest(manager=manager, package=package, repo=repo):
                    result = _resolve_dependency({
                        "manager": manager, "datasource": datasource,
                        "packageName": package, "depName": package,
                        "fileName": filename, "repository": f"Rubio-Enterprises/{repo}",
                        "currentVersion": "2.5.14", "updateType": "patch",
                        "depType": "dependency-groups",
                    })
                    self.assertEqual(result.get("enabled", True), enabled)


if __name__ == "__main__":
    unittest.main()


class DevcontainerPrebuildTests(unittest.TestCase):
    def test_floating_images_are_disabled_for_all_docker_managers(self) -> None:
        for manager in ("devcontainer", "dockerfile", "docker-compose"):
            for update in ("major", "minor", "patch", "digest", "pinDigest"):
                dependency = {
                    "manager": manager, "datasource": "docker",
                    "depName": "ghcr.io/rubio-enterprises/bookmark-scraper/devcontainer",
                    "packageName": "ghcr.io/rubio-enterprises/bookmark-scraper/devcontainer",
                    "currentVersion": "main", "updateType": update,
                }
                with self.subTest(manager=manager, update=update):
                    self.assertFalse(_resolve_dependency(dependency)["enabled"])
                    matching = [
                        rule for rule in CONFIG["packageRules"]
                        if _rule_matches(rule, dependency, {}) and "pinDigests" in rule
                    ]
                    self.assertEqual([rule["pinDigests"] for rule in matching], [False])

    def test_features_and_other_images_remain_managed(self) -> None:
        for package in (
            "ghcr.io/devcontainers/features/node",
            "ghcr.io/rubio-enterprises/agent-workspace",
            "ghcr.io/rubio-enterprises/bookmark-scraper/devcontainer-extra",
            "ghcr.io/rubio-enterprises-other/repo/devcontainer",
            "ghcr.io/another-owner/repo/devcontainer",
            "mcr.microsoft.com/devcontainers/base",
        ):
            dependency = {
                "manager": "devcontainer", "datasource": "docker",
                "depName": package, "packageName": package,
                "fileName": ".github/.devcontainer/devcontainer.json",
                "currentVersion": "1.2.3", "updateType": "patch",
            }
            with self.subTest(package=package):
                self.assertTrue(_resolve_dependency(dependency).get("enabled", True))

    def test_build_definition_does_not_run_runtime_lockfile_refresh(self) -> None:
        for rule in CONFIG["packageRules"]:
            if "postUpgradeTasks" in rule:
                self.assertFalse(_rule_matches(rule, {
                    "manager": "devcontainer", "datasource": "docker", "depName": "x",
                    "fileName": ".github/.devcontainer/devcontainer.json",
                }, {}))


class HostFirstRenovateTests(unittest.TestCase):
    def test_no_devcontainer_upgrade_task_or_feature_rule(self) -> None:
        self.assertNotIn("devcontainer upgrade", json.dumps(CONFIG))
        self.assertFalse(any(
            "devcontainer" in rule.get("matchManagers", [])
            for rule in CONFIG["packageRules"]
        ))

    def test_mise_manager_matches_image_mise_toml(self) -> None:
        self.assertEqual(CONFIG.get("mise", {}).get("managerFilePatterns"), ["/^image/mise\\.toml$/"])


class GenerateAfterUpdateTests(unittest.TestCase):
    """Renovate relocks through the repository's `just generate` (standards#1086)."""

    def test_every_update_runs_just_generate_in_branch_mode(self) -> None:
        self.assertEqual(CONFIG["postUpgradeTasks"], {
            "commands": ["just generate"],
            "fileFilters": ["**/*"],
            "executionMode": "branch",
        })
        for rule in CONFIG["packageRules"]:
            self.assertNotIn("postUpgradeTasks", rule)

    def test_renovate_writes_no_mise_lock(self) -> None:
        rules = [rule for rule in CONFIG["packageRules"] if "skipArtifactsUpdate" in rule]
        self.assertEqual(len(rules), 1)
        self.assertEqual(rules[0]["matchManagers"], ["mise"])
        self.assertIs(rules[0]["skipArtifactsUpdate"], True)
        self.assertEqual(set(rules[0]) - {"description"}, {"matchManagers", "skipArtifactsUpdate"})
        self.assertNotIn("skipArtifactsUpdate", CONFIG)
