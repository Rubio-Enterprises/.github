# .github

Org community files and shared workflows

Organization GitHub Actions workflows for `Rubio-Enterprises`: one injected
workflow, [`standards.yml`](./.github/workflows/standards.yml) (the Standards
Check; see [`docs/standards-check.md`](./docs/standards-check.md)), which the
`standards` organization ruleset runs on every repository with
`standards-onboarded = true`, plus the reusables that repositories call directly.
The Copier-era Gate Family workflows (`standards-gates.yml`, `typecheck-ts.yml`,
`lint-hooks.yml`, `build.yml`) and `cloud-setup-smoke.yml` were retired on the
standards v2 flag day.
In this workspace, the repository is checked out as `Governance/dot-github`;
its GitHub repository name remains `.github`.

## Table of Contents

- [Install](#install)
- [Usage](#usage)
- [Shared issue forms](#shared-issue-forms)
- [Reusable workflows](#reusable-workflows)
- [Runner routes and dependency updates](#runner-routes-and-dependency-updates)
- [Standards dependency](#standards-dependency)
- [scripts/](#scripts)
- [Release history](#release-history)
- [Contributing](#contributing)
- [License](#license)

## Install

This repository distributes workflow files and Renovate presets, not an
installable application. Clone it to inspect or maintain the shared files:

```bash
git clone https://github.com/Rubio-Enterprises/.github.git dot-github
cd dot-github
```

Repositories adopt standards with `npm init @rubio-enterprises/standards`, which
copies the starter `standards.yml` caller and `test-gate.yml`. The organization
ruleset injects the Standards Check; there is no `workflow-templates/` picker
installation.

## Usage

Use the shared Renovate preset in a consumer's `renovate.json`:

```json
{
  "extends": ["github>Rubio-Enterprises/.github"]
}
```

The Renovate runner must have access to the consumer repository. The preset
updates repository-owned runtime pins in `mise.toml` (the `mise` manager) and
disables the retired `copier` manager. Renovate writes no mise lock itself: after
every update it runs the repository's `just generate`, which relocks
`image/mise.lock` and runs the repository's other generation. See the workflow
contracts below before adding a reusable caller.

Updates that wait for a person get pull request slots after the updates that merge
by themselves: the preset gives non-major updates without automerge a `prPriority`
of -1. A repository's own rules apply after the preset, so if your `renovate.json`
turns `automerge` off in its `packageRules`, end them with a copy of that rule (the
second-to-last rule in `default.json`) to sort your holds last too.

Updates that merge by themselves share rolling pull requests, a stable and a pre-1.0 one
each: npm and Cargo minor and patch updates, Docker image minor, patch and digest
updates, and pins (`pin` and `pinDigest`). A branch merges only when all of its updates
pass, so one failing image holds the others. To take that image out until it is fixed,
add this rule after your other `packageRules`, naming the image:

```json
{
  "description": "Take valkey/valkey out of the org preset's groups until its update passes",
  "matchDatasources": ["docker"],
  "matchPackageNames": ["valkey/valkey"],
  "matchJsonata": ["groupName in ['stable non-major docker images', 'pre-1.0 docker images', 'stable dependency pins', 'pre-1.0 dependency pins']"],
  "groupName": null,
  "groupSlug": null
}
```

The image's update then gets a pull request of its own and the rest of its group can
merge. Remove the rule once that update has merged. If your rules turn `automerge` off
for images, clear every one you hold the same way: drop `matchPackageNames` and start the
JSONata with `automerge = false and`, as
[mac-dev-playbook#2197](https://github.com/Rubio-Enterprises/mac-dev-playbook/pull/2197)
does. A held update in a group holds every update in it.

The shared preset extends the native Dev Container manager to read
`.github/.devcontainer/devcontainer.json` as well as its default runtime
locations. Build-definition feature versions remain managed. Docker-datasource
images matching `ghcr.io/rubio-enterprises/<repo>/devcontainer` are excluded
from both updates and digest pinning: consumers intentionally use private,
floating `:main` prebuilds. Other images and Dev Container features keep their
existing policy. The runtime lockfile-refresh task remains scoped to
`.devcontainer/devcontainer.json`; it does not refresh build-definition locks.

## Shared issue forms

The canonical organization defaults live in [`.github/ISSUE_TEMPLATE/`](.github/ISSUE_TEMPLATE/):

| Form | Use for | Native issue type |
| --- | --- | --- |
| [Bug](.github/ISSUE_TEMPLATE/bug.yml) | Broken behavior or a regression | `bug` |
| [Enhancement](.github/ISSUE_TEMPLATE/enhancement.yml) | New or improved behavior | `enhancement` |
| [Refactoring](.github/ISSUE_TEMPLATE/refactoring.yml) | Structural code changes that preserve behavior | `task` |
| [Task](.github/ISSUE_TEMPLATE/task.yml) | Documentation, maintenance, infrastructure, or other concrete work | `task` |

Every form starts with only `intent:draft`; kind labels and Stage fields are not
assigned. Enhancement, Refactoring and Task capture the Intent: what is asked and
why. Their fields, in order, are Problem and Outcome (required), then Boundaries
and Open questions (optional). Boundaries holds "Must hold:" lines for what the
change must not break or change, and "Not in this issue:" lines for what it
leaves out. Open questions belong only when an answer would change the Outcome or
the Boundaries; leaving them empty is normal. Links go in the text where they are
used, to sources readers can open.

The Bug form's fields, in order, are Description, Steps, Expected behavior,
Actual behavior, Version / commit and Environment (required), then Reproduction
(optional). Actual behavior holds sanitized output or screenshots too. Bug intake
stays diagnostic: a complete reproduction is optional at filing, but needed
before unattended implementation.

Acceptance criteria are added later, in refinement; filing does not mean
approval. Examples are placeholders, not prefilled answers. Each form's type,
labels and fields match the `forms` that standards generates from its
[issue contract](https://github.com/Rubio-Enterprises/standards/blob/main/docs/issue-labels.md),
which `.github-private`'s daily Issue pipeline drift check compares.

Repositories without local issue templates inherit the complete set from this
public `.github` repository's default branch. Any local issue template or
`ISSUE_TEMPLATE/config.yml` overrides **the entire inherited set**, not just one
form. Review all local template locations (root, `.github/`, and `docs/`) and
remove redundant overrides through reviewed changes; a repository retaining an
override must maintain its complete local chooser. No release, renderer or
synchronization job is needed.

Before publishing, prepare compatible issue consumers, ensure the lowercase
native types and `intent:draft` label exist where used, and pilot the complete
chooser in one repository. Apply the organization label rename before merging
these forms: a form naming a label that does not exist files issues with no
state. These files do not provision GitHub metadata or change existing issues.
Required fields are not a universal enforcement boundary, particularly in
private repositories or for API/CLI-created issues.

## Reusable workflows

| Workflow | Purpose |
| --- | --- |
| [`e2e.yml`](./.github/workflows/e2e.yml) | Runs the E2E Lifecycle Script in the CI Image or the literal `just test-e2e` recipe, with nonempty JUnit proof |
| [`repository-image.yml`](./.github/workflows/repository-image.yml) | Builds the repository's CI Image (`devcontainer-ci:main`) from its own `Dockerfile` on the Build Service (amd64) and publishes single-platform indices. See [its contract](./docs/reusable-workflows/repository-image.md) |
| [`app-image.yml`](./.github/workflows/app-image.yml) | Builds one amd64 app or release image on the Build Service and copies it to GHCR (build check, candidate for a build-then-run job, or publish). See [its contract](./docs/reusable-workflows/app-image.md) |
| [`secret-scan.yml`](./.github/workflows/secret-scan.yml) | Scheduled trufflehog full-history deep-scan (the PR-range gitleaks scan runs in the package's `check:pr`) |
| [`standards.yml`](./.github/workflows/standards.yml) | Injected Standards Check: `standards check` / `standards check-pr` in a CI Image, literal `just` recipes otherwise; see [its contract](./docs/standards-check.md) |
| [`release-please.yml`](./.github/workflows/release-please.yml) | release-please with the `rubio-release-please` App token, a root `uv.lock` refresh and auto-merge on the release PR; called by the starter `standards.yml` when `release-please-config.json` exists; see [its contract](./docs/reusable-workflows/release-please.md) |
| [`tag-app-image.yml`](./.github/workflows/tag-app-image.yml) | Pushes the next release tag of an App Image that wraps or forks another application, which starts the caller's `image.yml`; called on a weekly schedule; see [its contract](./docs/reusable-workflows/tag-app-image.md) |
| [`codewiki-pages.yml`](./.github/workflows/codewiki-pages.yml) | Deploys a committed CodeWiki (`docs/codewiki/`, minus `temp/`) to GitHub Pages when the starter caller finds `docs/codewiki/metadata.json`; see [its contract](./docs/reusable-workflows/codewiki-pages.md) |

Project workflows use the tools in the base image named by the repository's
Dockerfile. Hosted jobs log into GHCR with `packages: read` and run the same
`just` recipes as a laptop.

Tests are not centrally executed: each onboarded repository gates landing
through its own starter `.github/workflows/test-gate.yml` required status (the
Test Gate).

E2E callers must grant `contents: read`, `checks: write` and `packages: read` to their calling
job, and their test runner must produce `reports/test-e2e/junit.xml`. The reusable
publishes a JUnit GitHub Check on writable-token runs. Fork pull requests and
Dependabot runs retain annotations, the job summary, and artifacts without
attempting a Checks API write. The E2E command's exit status remains the gate.

## Runner routes and dependency updates

Workflows select capabilities from the private org `RUNNERS` JSON map. Each
route has its own hosted fallback for public callers:

| Route | Self-hosted | Hosted fallback |
| --- | --- | --- |
| `small` | `linux-x64-small` | `ubuntu-slim` |
| `medium` | `linux-x64-medium` | `ubuntu-latest` |
| `docker`, `kvm` | `linux-x64-large` | `ubuntu-latest` |
| `image` | `linux-x64-image` | self-only `linux-x64-image` |
| `imagexl` | `linux-x64-imagexl` | self-only `linux-x64-imagexl` |
| `arm` | `linux-arm64` | `ubuntu-24.04-arm` |
| `macos` | `macos-arm64` | `macos-26` |

The project router keeps admitted private CI Image labels and native macOS routes.
Non-image Linux project execution requires Docker: generic small/medium self-hosted
routes use `docker`, while the public `ubuntu-slim` fallback becomes `ubuntu-latest`.

The shared Renovate preset in `default.json` schedules ordinary updates on
weekends in `America/Chicago`; vulnerability alerts remain immediate. Existing
package-specific schedules still apply. While a temporary backlog drain is on,
the weekend schedule is lifted and updates open every day.

### Workflow delivery

The organization ruleset loads `standards.yml` from `main`; Terraform owns
the ruleset and ref. Reusable workflows and actions also follow
`@main`. Reviewed merges take effect without release-please, floating tags or
a separate publication request. Recover a regression with a reviewed revert.

## Standards dependency

Standards content is baked into `ghcr.io/rubio-enterprises/base:main`. Each
repository's Dockerfile pins the base and runner images by digest
(`base:main@sha256:…`). Renovate opens one grouped pull request that moves both
pins, and merges it on a later run once the Checks pass; a repository is usually
less than a day behind `:main`. While the shared preset's `schedule:weekends` is
on, the pull request opens only in the repository's weekend window
(America/Chicago) and a repository can be up to a week behind;
[.github#618](https://github.com/Rubio-Enterprises/.github/pull/618) lifted that schedule for a
backlog drain.
Publishing a new base does not start repository builds. A new repository starts
unpinned until its first Renovate pull request. A Release Pin still uses a
different tag with an issue link. Decision:
[ADR-0048](https://github.com/Rubio-Enterprises/standards/blob/main/docs/adr/0048-pin-the-base-image-by-digest-in-each-repository.md).

Internal `.github` workflow/action calls follow `@main`; the shared Renovate
preset disables updates and digest pinning for that exact dependency, including
TestFlight callers. Third-party actions retain SHA pins and normal updates.

## scripts/

There is no root `scripts/` directory. The previous
`rotate-sops-recipients.sh` SOPS-recipient rotation helper was removed alongside
[`standards#51`](https://github.com/Rubio-Enterprises/standards/pull/51)
(the org-wide SOPS walk-back). Replacement guidance for CI secrets lives in
[`standards/docs/secrets.md`](https://github.com/Rubio-Enterprises/standards/blob/main/docs/secrets.md)
(GitHub Environment secrets with required reviewers). Workflow implementation
helpers still live under `.github/scripts/`.

## Release history

- 2026-05-21 — `v1.1.20`: `copier-sync.yml` began reading
  `_rubio_template_version` (introduced by
  [`standards/template/v1.24.0`](https://github.com/Rubio-Enterprises/standards/releases/tag/template/v1.24.0))
  with `_commit` fallback. Backward-compatible for older standards templates.
  Task #15 phase 2. That workflow has since been retired.
- 2026-05-20 — Reconciled `v1` floating tag off its collision with `v1.1.19`
  (`89a811f`). One-time backfill of the floating-tag floor-advance ritual
  mandated by
  [`standards#12`](https://github.com/Rubio-Enterprises/standards/pull/12).

## Contributing

Organization maintainers should raise questions in this repository's GitHub
issues and submit changes through pull requests following
[.github/PULL_REQUEST_TEMPLATE.md](.github/PULL_REQUEST_TEMPLATE.md).
Use a Conventional Commits title, link the work item, and fill in What?, Why?,
How? and Testing? (with feedback, dependencies and screenshots when relevant).
Keep the body within 400 words. See also [CONTRIBUTING.md](CONTRIBUTING.md),
[CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md) and [SECURITY.md](SECURITY.md).

This bootstrap repository uses Docker, git and `just`; all project toolchains
stay inside the image. After a GHCR login:

```bash
just build-dev
just setup
just check
just test
```

To run only the issue-form tests:

```bash
just exec uv run --frozen pytest tests/test_issue_forms.py
```

These checks validate source paths and form structure, not GitHub rendering or
submission behavior.

CI runs workflow validation (`validate`) and the repository-local `bootstrap-test-gate`; both are
required.
All workflow and action changes ship on merge to `main`; review their consumer
impact before landing.

## License

[MIT](LICENSE) © 2026 Rubio Enterprises.
