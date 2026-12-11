# AGENTS.md

This file provides guidance to Claude Code (claude.ai/code) and other agents when
working with code in this repository. `CLAUDE.md` is a symlink to this file — **edit
`AGENTS.md`**.

## What this repo is

`Rubio-Enterprises/.github` (local dir `Governance/dot-github`, remote `origin =
git@github-personal:Rubio-Enterprises/.github.git`). Public org repo holding the
**GitHub Actions workflows** that run the onboarded repositories' PR checks: the
injected **`standards`** Required Workflow, plus the reusables a repository's starter
`.github/workflows/standards.yml` (or a release workflow) calls. In the three-repo
governance system it is the *delivery vehicle*: `standards` ships the checks in
`ghcr.io/rubio-enterprises/base:main`, **this repo runs them in CI**, and
`dot-github-private` enforces repo settings (the `standards` and `test-gate` rulesets
target `standards-onboarded = true`).

This is a **bootstrap repo**, not standards-onboarded: the injected workflow skips
`Rubio-Enterprises/.github`, and there is no `lefthook.yml`. Its own tests and workflow
linters still run in the dev image through `just`.

## Local commands

First command: `just build-dev`. Host prerequisites are Docker, git and `just`, plus a
GHCR login. Never install project toolchains on the host.

- `just setup` syncs the test dependencies into the project volume.
- `just test` runs the contract suite and writes `reports/test/junit.xml`.
- `just check` runs actionlint and zizmor, including the central composite actions.
- `just exec <command...>` runs a command in the same image. For one test:
  `just exec uv run --frozen pytest tests/test_host_first.py::Build::test_mismatched_copy_cannot_move_main`.
- `just shell` opens an interactive shell. `just fmt` and `just check-pr` expose the
  base image's commands, but full standards onboarding is not claimed for this bootstrap.

Pins live in `image/mise.toml`; repository code and language tools execute only in
Compose. The editor attaches through `.devcontainer/devcontainer.json`.

## The workflows (`.github/workflows/`)

**`standards.yml` — the injected Required Workflow** ([`docs/standards-check.md`](docs/standards-check.md)).
The `standards` org ruleset injects it into every repository with `standards-onboarded = true`.
The route job selects a project runner. CI Image jobs call `standards check` and
`standards check-pr`; other jobs use the repository's literal `just` recipes.
Terraform owns the injected ref at `refs/heads/main`.

**`test-gate.yml` — the injected Test Gate** ([`docs/test-gate.md`](docs/test-gate.md)).
Before changing its routing, policy reader, Lifecycle execution, JUnit validation or
artifact consumers, read that contract and its Release Check qualification interface.
Each execution leg keeps `reports/` and attempted `package` output from `dist/` for
seven days, including failures and default-branch runs. Read the artifact naming
and file-boundary contract before changing output paths or adding a consumer. The org ruleset
requires the workflow identity; the required result stays `test-gate`, aggregating
`test-gate-linux` and `test-gate-macos`, plus the pull-request `image` job, which waits for the
repository's own image.yml run (`scripts/test-gate-image.py`): a ruleset workflow cannot call that file.
Every workflow_call caller grants `actions: read` for it. The macOS job preserves shape-mode coverage
or runs declared `ci-test-macos` concerns directly; the Linux job skips those also in
`ci-test-macos-only`. Where the repository's base has
`standards test-gate`, one call of it decides a leg and checks the proof manifests
the pull request adds or changes; otherwise the leg keeps its own selection loop and
fails on any manifest. A macOS Shape takes the command from the standards package its
Dockerfile names: the newest npm release when the Dockerfile says `main`, whatever digest
it pins. The command's rules live in standards'
[`docs/test-gate.md`](https://github.com/Rubio-Enterprises/standards/blob/main/docs/test-gate.md),
not here. Repositories keep only exception
reasons in `.github/standards.toml`. `bootstrap-test-gate.yml` independently tests this source repo.

The Copier-era gate workflows (`standards-gates`, `lint-hooks`, `typecheck-ts`, `build`),
`cloud-setup-smoke`, the `devcontainer-run` project-execution action and the Copier Renovate
preset are retired (standards v2 flag day, 2026-10-31).

**Reusables** — invoked via `uses:` / `workflow_call` from a repository's starter
`standards.yml` (or a release workflow):

| Workflow | What it does |
| --- | --- |
| `project-route.yml` | Selects native runs-on JSON for project jobs from declared platform/size, RUNNERS and central CI Image admission. Read [`docs/reusable-workflows/project-route.md`](docs/reusable-workflows/project-route.md) before changing routing, adding a caller or skipping image-job bootstrap |
| `actions/macos-tools` | Bootstrap mise or provision locked repository tools and optional base runners on macOS and Linux. Use `runners: ''` for repository-only provisioning. Both macOS workflows share its recipe dispatcher; see `docs/test-gate.md` for the cache/environment contract |
| `default-branch-check.yml` | Read-only whole-tree Standards and production Test Gate execution. Before changing its callers or triggers, read `docs/standards-check.md`'s default-branch contract |
| `standards-cache.yml` | Verifies public default-branch heads (`docs/reusable-workflows/standards-cache.md`). Writes, on the default branch, the weekly workspace-local trivy-database cache the injected `standards` job restores (its pull-request runs cannot share caches); the starter caller runs it on push to `main` and dispatch with `packages: read`. Keys must match `standards.yml`'s (`tests/test_standards_cache.py`) |
| `release-please.yml` | release-please with the `rubio-release-please` App token; the starter caller runs it when `release-please-config.json` exists. See [`docs/reusable-workflows/release-please.md`](docs/reusable-workflows/release-please.md) |
| `repository-image.yml` | Builds the repository's `ci` target from its own `Dockerfile` on the Build Service (amd64) and publishes `devcontainer-ci:main`; dev images are never built or published (host-first shape §7). See [`docs/reusable-workflows/repository-image.md`](docs/reusable-workflows/repository-image.md) |
| `app-image-pipeline.yml` | One App Image, built once, tested and promoted: a candidate on the Build Service (amd64) or natively on the arm pool, tier 1 structure checks, a smoke test, the repository's `just test-image` (`bin/test-image.sh`), then a retag of the tested digest. `heavy-build: true` moves the amd64 build to the heavy image pool. Callers grant `contents: read`, `packages: write` and `id-token: write`. Read [`docs/reusable-workflows/app-image-pipeline.md`](docs/reusable-workflows/app-image-pipeline.md) before changing the job graph or where repository code may run |
| `app-image.yml` | The pipeline's builder, called only by it (amd64 only, private repositories): a `candidate` image or a `promote` of a tested candidate. Callers grant `contents: read`, `packages: write` and `id-token: write` on every calling job. Repository code never runs in the credentialed `build` job: the Dockerfile consumes `/opt/standards` from the base image, not an installed npm bundle. Read [`docs/reusable-workflows/app-image.md`](docs/reusable-workflows/app-image.md) before changing it; its job's `job_workflow_ref` is on the Private CA's allowed list in mac-dev-playbook |
| `pages.yml` | Build a site with the shared Lifecycle dispatcher on the Test Gate's project route, then deploy a declared directory to Pages. Refuses repositories with CodeWiki metadata. Before changing inputs, build environment or deployment, read [`docs/reusable-workflows/pages.md`](docs/reusable-workflows/pages.md) |
| `codewiki-pages.yml` | Push-to-default deploy of a committed CodeWiki (`docs/codewiki/` minus `temp/`, requires the `index.html` viewer) to Pages; the starter caller runs it when `docs/codewiki/metadata.json` exists. Caller grants `contents: read`, `pages: write`, `id-token: write`; Pages enablement/visibility is `.github-private` Terraform's. See [`docs/reusable-workflows/codewiki-pages.md`](docs/reusable-workflows/codewiki-pages.md) |
| `secret-scan.yml` | Scheduled / dispatched trufflehog full-history scan (`mode: trufflehog`, `--results=verified`); rejects any other mode. The PR-range gitleaks scan runs in the package's `check:pr` |
| `e2e.yml` | Runs `bin/setup.sh` and `bin/test-e2e.sh` in a CI Image, otherwise `just setup` and `just test-e2e`; requires executed JUnit cases at `reports/test-e2e/junit.xml`. Uses `project-route.yml`, including the native macOS route |
| `testflight.yml` | The signed Apple build reusable — see [`docs/reusable-workflows/testflight.md`](docs/reusable-workflows/testflight.md) and [ADR-0002](docs/adr/0002-shared-apple-testflight-release-architecture.md) |
| `bump-brew.yml` | Bumps a `:git`-strategy Homebrew formula in `homebrew-tap` to the **release tag that triggered the caller** — rewrites the top-level source `tag:` + `revision:` and inserts/updates `version` (no tarball/sha256, since `:git` formulae build from source) |

`bootstrap-test-gate.yml`, `copilot-setup-steps.yml` and `workflow-validation.yml` are this repo's own
ops, not reusables: the bootstrap gate runs `tests/` and the dependency review and reports
`bootstrap-test-gate`, which `.github-private` requires with `validate` (`just check`). Keep
both names unique among this repository's pull-request checks: its own skipped runs of the
injected workflows report `test-gate`, `dependency-review` and their other job names;
`copilot-setup-steps` pins Copilot to a hosted runner because this repo is public.

`bump-brew.yml` is invoked from a consumer's **release/tag workflow**, not from `standards.yml` (the Go/Swift CLIs that ship a `:git` formula in the tap call it on release). Push auth: preferred is the **rubio-tap-push App** — callers use `secrets: inherit` and the reusable mints a per-run token (contents:write, scoped to the tap repo) from the `TAP_PUSH_APP_ID`/`TAP_PUSH_APP_PRIVATE_KEY` org secrets. A caller that does not pass them fails fast with an explicit error. **Filename ≠ display name** — the file is `bump-brew.yml` (renamed from `bump-homebrew-git`) but its internal `name:` still reads `bump-homebrew-git (reusable)`; `uses:` the *path* `…/bump-brew.yml@main`.

CI images build the caller's root Dockerfile `ci` target. The central
`repository-image` action handles build, secret scan and publication;
`build-service` owns the shared mTLS transport and client tool installer.

There is intentionally **no `workflow-templates/`** (org "New workflow" picker starters).
Repositories join the onboarded set with `npm init @rubio-enterprises/standards`, which copies
the starter `standards.yml`; the Test Gate is centrally injected.

## Workflow delivery

Reviewed merges to `main` deliver workflow files, reusables and actions.
There is no separate publication request, floating-tag movement or release-please
release for this repository. Recover regressions through reviewed reverts.

## Cross-cutting workflow patterns (easy to break when adding/editing a reusable)

- **Source-repository no-op guard.** Consumer-shaped workflows declare direct triggers so
  GitHub accepts them as required-workflow plumbing, but `.github` itself cannot satisfy those
  consumer contracts. Guard direct `pull_request` and `merge_group` events from this source
  repository explicitly. The Rust workflow skips its workload and lets the bucket report the
  source no-op; consumer direct events and `workflow_call` remain strict.
- **Runner Route selection.** Private org variable `RUNNERS` is a JSON map;
  `org-ops ci mode` owns live values. Each key has an independent hosted
  fallback, so public consumers (which cannot see private org variables)
  remain runnable. Use
  `runs-on: ${{ fromJSON(vars.RUNNERS || '{}').small || fromJSON('["ubuntu-slim"]') }}`
  for small work. Route by actual capability:

  | Key | Self-hosted | Hosted fallback | Work |
  | --- | --- | --- | --- |
  | `small` | `linux-x64-small` | `ubuntu-slim` | small work without Docker |
  | `medium` | `linux-x64-medium` | `ubuntu-latest` | multi-GiB work without Docker |
  | `docker` | `linux-x64-large` | `ubuntu-latest` | x64 Docker/Compose/builds |
  | `image` | `linux-x64-image` | `linux-x64-image` (self-only) | Build Service client jobs (Dev Container Images) |
  | `imagexl` | `linux-x64-imagexl` | `linux-x64-imagexl` (self-only) | App Image builds that set `heavy-build`: at most two at a time |
  | `kvm` | `linux-x64-large` | `ubuntu-latest` | nested x86 virtualization |
  | `arm` | `linux-arm64` | `ubuntu-24.04-arm` | ARM builds, VMs, Playwright |
  | `macos` | `macos-arm64` | `macos-26` | Xcode and signing |

  Project workflows use the shared router. Small/medium jobs outside a CI Image need Docker: generic self-hosted routes use the `docker` route, and `ubuntu-slim` becomes `ubuntu-latest`. Native macOS projects retain `macos` for Xcode.
  `bump-brew` uses `arm` and its Ruby preflight can install
  through passwordless sudo on Tart Ubuntu. Long Xcode builds such as `testflight` use `macos`.
- **Size and platform are DECLARED as custom properties, never derived from files.**
  `standards.yml` routes from the repository's `ci-platform` (`linux`/`macos`) and `ci-size`
  (`small`/`medium`) custom properties (hand-authored in `.github-private` Terraform). The route
  reusable uses event properties or the base repository properties API before checkout. Admitted
  small/medium self-hosted jobs select their CI Image labels. The injected workflows
  opt in with `inspect-image-inputs: true`. For their Linux `linux`/`test`
  pull-request and merge-group calls, image-input changes or an uncertain comparison
  select Docker and build the checkout's Dev Image instead. Before changing detection
  or adding an image-input path, read `docs/reusable-workflows/project-route.md` for
  compare-API limits, rename/deletion handling and the canary. On a macOS Shape,
  this applies to `standards-linux` and any CI-Image-eligible Linux `test` leg.
  Native macOS jobs do not inspect image inputs.
  The medium route falls back to hosted `ubuntu-latest` (8 GB), never the small fallback.

## Renovate config — two files, two roles

- **`default.json`** is the **org-wide shared preset**. Every consumer's `renovate.json` does
  `extends: ["github>Rubio-Enterprises/.github"]`, which resolves to this file — so editing it
  changes Renovate behavior across onboarded consumers. The shared preset schedules
  ordinary update branches for weekends in `America/Chicago` (`schedule:weekends`); during the
  temporary backlog drain below, that preset is removed and branches open at any time.
  Package-specific rules may have narrower schedules. Security vulnerability alert PRs retain
  Renovate's immediate default. Key rules: the built-in **`mise` manager is on** (runtime pins in a
  repository's `image/mise.toml` are repository-owned; the check-tool pins live in the Standards Package);
  the **`copier` manager is off** (Copier is retired); **`github-actions` manager disabled for the
  starter `.github/workflows/standards.yml`** outside this repository (its action pins advance in the
  package's starter, and a local bump would show as Starter Drift); first-party `Rubio-Enterprises/.github`
  workflow/action dependencies are disabled in every filename, including
  TestFlight callers, with digest pinning disabled. Third-party updates retain
  their existing policy;
  **Terraform core-version bumps disabled** (`terraform` manager, `required_version` depType only —
  providers and modules still update): Renovate raises the constraint in git while the *executing*
  version is the HCP workspace's own `terraform-version` setting, which lives outside git, so a
  merged bump breaks `terraform init` for every run in that workspace until someone raises the
  setting by hand. That went unnoticed for two weeks in `agent-workspaces` and was found only when
  an outage fix could not be applied, so core raises are a paired operator move, not maintenance.

  **Hold majors and language feature versions; everything else automerges after the wait
  when green.** Hold only what can change what code means, or images that cannot age:

  - **Majors** as classified by Renovate, including updates from 0.x classified as major.
    The final rule makes them drafts and limits them to one concurrent branch and PR against
    the shared Renovate backlog. They follow the shared schedule; closing one declines that
    version. The TypeScript 7 cap still suppresses that migration below 7 while peers are
    incompatible; a major draft alone would not suppress it.
  - **Language feature versions:** Python minor updates in mise, asdf, `.python-version`,
    workflow inputs, Dockerfile pins and Docker Hub images; Go minor updates to `go.mod`
    `go` and `toolchain` directives. Hold them like majors because a feature version can
    remove APIs or strand dependencies. Patch updates inherit automerge.
  - **Undated third-party images:** non-Docker-Hub registry updates and third-party Docker
    Hub digest and `pinDigest` updates need a person, because the seven-day wait cannot age
    an update without a date. Docker Official Image digests and org-owned GHCR images keep
    their existing exceptions. An update that does carry a date still waits its seven days,
    except a Docker Official Image `digest` update: Renovate dates it by its tag's newest
    push, so a tag rebuilt more often than weekly never aged, and it skips the wait.
    The central runner ages non-Docker-Hub tags itself: it offers Renovate only tags it
    first saw at least seven days ago and marks those minor and patch updates with
    `<!-- renovate-release-age:` in `prBodyNotes`. The rule after the undated rule re-arms
    automerge only for marked updates. The runner also marks a digest or `pinDigest`
    update of these images and of third-party Docker Hub images when it first saw the
    tag on that digest at least seven days ago; the rule after the Docker Hub digest rules
    re-arms those. Keep the marker prefix equal to `.github-private`'s
    `.github/scripts/renovate-release-age.py`. Unmarked updates and majors keep the
    posture above.

  Stable and pre-1.0 minor, patch, pin, digest and `pinDigest` updates use Renovate-side
  automerge after the applicable release-age checks and green CI. The seven-day default and
  existing age exemptions stay in place. The first package rule restates the seven days for
  every package: `config:best-practices` extends Renovate's `security:minimumReleaseAgeNpm`,
  whose rules (3 days for npm, none for npm `bump` updates) would otherwise beat the
  top-level setting. Keep it first, so only the exemptions after it shorten the wait. Every ordinary `pin` update skips the wait: a pin
  writes the version the range already allows, usually the one the lock already resolves,
  so it adopts no new release, and Renovate gives it no timestamp
  ([renovatebot/renovate#40288](https://github.com/renovatebot/renovate/issues/40288)), so
  a soaked pin would stay pending forever. Pins still merge only when green; `pinDigest`
  and version updates keep the wait.
  Semver allows breaking changes in 0.x minors: CI only guards what it exercises.
  Keep both automerge rules before the language and image holds and the major draft rule
  last, so grouping and fast lanes cannot re-arm a hold. The Dependency Dashboard shows
  the backlog and does not require approval. Disabled updates are not held PRs.

  **Updates that wait for a person sort last.** The second-to-last rule gives every
  non-major update whose `automerge` is still off a `prPriority` of -1. Renovate sorts a
  repository's branches by `prPriority` before update type and title, and creates them in
  that order until a concurrency or hourly limit stops it, so updates that merge by
  themselves take free slots first (owner's decision of 2026-12-01; on that day four of the
  five open slots in mac-dev-playbook waited for a person). Its JSONata reads the value the
  rules above left, so it covers every hold in the preset; `matchUpdateTypes` keeps it out
  of the passes that run before the update type is known. A repository whose own
  `renovate.json` turns `automerge` off must repeat the rule as the last of its own
  `packageRules`, because those apply after the preset (mac-dev-playbook does). Majors keep
  priority 0 and their own limit of one: they still open only when no other Renovate PR is
  open, and in an otherwise empty repository they now sort ahead of the person-merge
  updates. Open PRs keep their slots until merged or closed.

  The first two `customManager`s track the
  `# renovate: … jdx/mise` workflow `MISE_VERSION:` cold fallback and
  `# renovate: … astral-sh/uv` workflow `version:` marker, respectively.
  The mise tags are v-prefixed and need `extractVersionTemplate`; uv tags
  are bare semver (`0.12.1`). The third tracks git-sourced entries in
  `home/.chezmoidata/uv-tools.toml`: recursive matching first binds one TOML table to its GitHub
  repo, then replaces only that table's `version` line. A narrow package rule owns
  `pinDigests: true` (the field is not valid inside a custom manager), bootstrapping tag-only
  entries before update classification; the explicit replacement always writes
  `version = "<sha>"  # <tag>`.

  **Renovate writes no mise lock; `just generate` does.** The first package rule sets
  `skipArtifactsUpdate` for the `mise` manager, and the top-level `postUpgradeTasks` runs
  `just generate` in branch mode after every update, from any manager, keeping every changed
  file (`fileFilters: ["**/*"]`). The standards `generate` Recipe relocks `image/mise.lock`
  for the fleet's three platforms in the base the repository's Dockerfile names, rebuilds the
  dev image and runs `bin/generate.sh`; the central runner allowlists only `^just generate$`
  (standards#1086, Decisions 5 and 6). A repository config drops its own `postUpgradeTasks`.

  **Mise lock sidecars** (`**/.mise/locks/**`) are generated outputs, not independent
  manager inputs. Their pins still update through `image/mise.toml`, and `just generate`
  commits the regenerated sidecars with `image/mise.lock`. Keep mise lock maintenance
  on. `ignorePaths` replaces the inherited list, so preserve the module/test defaults
  alongside the sidecar glob when editing it. The one deliberate omission is `**/test/**`:
  dotfiles keeps a fixture under `scripts/test/` that its custom manager must update with
  the pin it mirrors. On 2026-11-21 that was the only manager file under any `test/`
  folder in the org.

  **Dockerfile `ARG`/`ENV` `…_VERSION` pins** ride the shipped `customManagers:dockerfileVersions`
  preset (in `extends`) rather than a hand-rolled regex, because the built-in `dockerfile` manager
  reads only `FROM` lines.

  The following consumer-driven rules are worth knowing before editing this file:

  - **The `deb` datasource has no default registry.** A `datasource=deb` marker carrying no
    `registryUrl` looks up `null` and the pin silently never advances — verified against renovate
    43.288.0, the major `renovatebot/github-action@v46.1.14` defaults to and therefore what
    `.github-private`'s runner executes. The preset supplies no `deb` registry: a registry's
    `suite=` is **coupled to the consumer's Debian base image**, so a consumer that adds a `deb`
    marker puts a `registryUrl=` field on its own `# renovate:` comment line, which keeps the
    suite beside the `FROM` that determines it.
  - **The stable-version guard is `!/^v?0/`, not `!/^0/`.** Renovate evaluates
    `matchCurrentVersion` against the raw `currentValue`, so the shorter predicate classifies
    `v0.5.5` as stable. The standing safe rule and every stable npm, Cargo, and pin group use
    `!/^v?0/`; their pre-1.0 counterparts use the complementary `/^v?0/`.
  - **Stable and pre-1.0 grouping is deliberately disjoint.** npm and Cargo minor/patch updates,
    plus pin and pinDigest updates, have distinct current-version predicates, names,
    and slugs. Both inherit their respective standing automerge rules. A pre-1.0 update
    that fails its checks cannot stall the stable branch. These rules apply only when no
    earlier rule has assigned `groupName`, preserving narrower monorepo groups.
    Their guard is `$not($exists(groupName)) or groupName = null`: every ungrouped update
    carries `groupName: null`, and JSONata's `$exists` is true for a null value, so the earlier
    `$exists(groupName) = false` never matched and each update opened its own PR.
    Later local groups (GitHub Actions, tool runtime dependencies and first-party tool pins)
    set both name and slug so their safer coupled-update boundaries remain authoritative.
  - **Docker image groups take only updates that merge by themselves.** Stable and pre-1.0
    docker minor, patch and digest updates share one rolling branch each per repository.
    Renovate automerges a branch only when every upgrade in it has automerge on, so one held
    image would hold the group. Their guard adds `automerge = true`, and the two rules sit
    after every image hold and re-arm and before the prPriority and held rules, so they read
    the final preset decision. A repository's own rules run after the preset: a repository
    that turns automerge off for an image must also clear `groupName` and `groupSlug` as the
    last of its own `packageRules` (mac-dev-playbook does). README.md shows that rule and
    the one that takes a single failing image out. Docker Hub `python` digests join these
    groups rather than the python runtime group, which keeps only version updates.
  - **Pin groups replace Renovate's Pin Dependencies group.** Renovate merges its own `pin`
    and `pinDigest` objects, which name Pin Dependencies, between its two passes of
    `packageRules` (`flatten.ts`), so the second pass saw a group and the guarded pin rules
    never applied: one held pin, usually a third-party image digest, held every pin in the
    repository for days. The top-level `pin` and `pinDigest` objects clear that group, and the
    stable and pre-1.0 pin rules carry the docker groups' `automerge = true` guard and sit
    just before them for the same reason. A held pin opens its own pull request. The test
    harness models the update-type merge between the two passes.

  Tool runtime updates to `rubio-cli-kit` or `typer` use `fix(deps)` so release-please
  cuts a tool release. Group related non-major updates: a kit release can raise its Typer
  floor, and separate branches can make `uv lock` reject the kit branch. A grouped branch
  automerges only if every member allows it. Typer keeps the global seven-day soak; the kit
  and first-party tool pins retain their existing release-age exemptions. The dotfiles tool
  registry group is stable-only; pre-1.0 tool pins follow the standing policy outside it.

  **`platformAutomerge` stays off outside the canary.** The require-review fallback uses
  Renovate's own merge engine as the bypassed Renovate App. It waits for every check to pass;
  GitHub-native auto-merge waits only for required checks. The rule before the `prPriority`
  rule turns native auto-merge on for the repositories it lists (riveroaks-scraper first):
  `.github-private`'s `renovate-approve.yml` approves those pull requests, so GitHub merges
  them minutes after their required checks pass. List a repository there only when every
  check on its pull requests is required, and together with its entry in `.github-private`'s
  `.github/renovate-approval-policy.json`. The approver reads each body's Update column,
  which the rule before the canary restores for the Merge Confidence datasources.

  **`rebaseWhen: "conflicted"` is the exact org-wide posture.** Falling behind
  `main` alone does not trigger a rebase, even for automerge PRs. Org rulesets set
  `strict_required_status_checks_policy = false` (`.github-private`'s
  `governance.tf` and `main.tf`), so merging does not require an up-to-date branch.
  In the 2026-10-13–16 wave, 773 of 849 Renovate linux-x64 jobs ran on
  later-superseded commits, costing about eight slot-hours per day. The accepted
  trade-off is that a PR can merge after being tested against an older `main`.
  Keep this manager-agnostic setting at top level. Consumers using untagged `github>Rubio-Enterprises/.github`
  resolve `default.json` from the default branch (`main`), so this policy takes
  effect on their next Renovate run after merge, without a release or
  floating-major tag update.

  **The per-repository admission limits are `commitHourlyLimit: 1`, `prHourlyLimit: 1`,
  `prConcurrentLimit: 5`, and `branchConcurrentLimit: 5`.** A temporary backlog drain raises
  both hourly limits to 5 and removes `schedule:weekends` so branches open every day. End it
  once the Dependency Dashboards' Awaiting Schedule and Rate-Limited entries total below about
  20, not counting weekly lock file maintenance or the "Create all rate-limited PRs at once"
  button (owner's decision of 2026-12-02; the mark was about 100 before): revert both hourly
  limits to 1 and restore `schedule:weekends`, with their tests. The hourly commit limit is the direct
  consumer-CI guard because it counts both new branch pushes and automatic rebases; the PR limit
  separately bounds new PR admission. The concurrent limits bound future ordinary branch/PR
  population but do not close the existing backlog. All four are per repository, not org-wide.
  Explicit force modes and security PRs remain operationally separate, and force is never cleanup.

  **The lockFileMaintenance rule carries `minimumReleaseAge: "0 days"` for the same reason —
  a second, independent starvation.** Under the global 7-day soak Renovate stamps its own
  `renovate/stability-days` *pending* status whenever any refreshed transitive release is
  younger than 7 days; its merge engine waits for ALL checks including that one, and each
  weekly refresh pulls new young releases that re-arm the clock, so the PR stays
  green-but-unmergeable forever (`standards#404`: 8 days, hand-merged 2026-08-03). This does
  NOT generalize to ordinary third-party updates: a *soaking* PR whose clock genuinely runs out
  is working as designed and must not get an age-0 carve-out. The separate first-party source
  and tool-dependency exemptions have a different justification: the org deliberately publishes
  and gates those releases itself, so the third-party supply-chain quarantine does not apply. For
  lockfile maintenance, the distinction is instead whether new content structurally re-arms the
  clock before it can expire.
- **`renovate.json`** is *this repo's own* config and merely `extends` the preset above.

## Agent skills

### Issue tracker

Issues are tracked in GitHub Issues; external PRs are not a triage request surface.

### Triage labels

Issue states and Gates follow the [organization standard](https://github.com/Rubio-Enterprises/standards/blob/main/docs/agents/triage-labels.md).

### Domain docs

This is a single-context repo: use root `CONTEXT.md` and root `docs/adr/` when they
exist. See `docs/agents/domain.md`.

## Conventions

- **Architecture decisions**: an ADR records why a rule exists. Before changing a decision, check
  `docs/adr/` for an accepted ADR; reversing one needs a superseding ADR. Write one only if a
  person approved it: in the session, or in an approved plan or `spec:agent` issue that
  names the ADR. Otherwise the PR description is the record. Follow
  [the format](docs/adr/0001-record-architecture-decisions.md), which states the ADR test.

Use Conventional Commits titles. There is no release-please, local commitlint or
lefthook in this repo. Default branch is `main`; open PRs as drafts by
default per the global git-workflow rules.
