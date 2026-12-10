# Project runner routing

`project-route.yml` selects a runner for project commands without running them. The caller keeps
its own checkout, setup, checks, Lifecycle Tasks, services and required job name. Repository-agnostic
jobs and image builders do not use it.

```yaml
jobs:
  route:
    uses: Rubio-Enterprises/.github/.github/workflows/project-route.yml@main
  test-gate:
    name: test-gate
    needs: route
    runs-on: ${{ fromJSON(needs.route.outputs.runner) }}
    # Keep this repository's steps here.
```

## Inputs and outputs

The optional `route` input defaults to `auto`: `ci-platform=macos` selects `macos`; otherwise
`ci-size` selects `small` or `medium`. These declarations are organization custom properties,
not inferred from project files. When either property is missing from the event, the router reads
the base repository's properties API. A re-run (`run_attempt` above 1) always reads that API,
because it replays the original event's property snapshot. API errors fail the route rather
than silently selecting small.
Missing property values use their organization schema defaults, `linux` and `small`.

The `linux` input selects `ci-size` regardless of `ci-platform`, with the same
CI Image selection and fallback rules as for a Linux repository. It still reads
and validates both declarations and returns `platform` so a caller can schedule
a separate native leg. The injected Standards Check uses this selection;
default `auto` callers retain their native macOS route.

The `test` input follows auto selection unless the optional `ci-test-route` property
is set to `small`, `medium`, `docker`, `arm` or `macos`. A missing override in event
metadata triggers a base-repository properties API read. Missing/null/empty values
mean no override; other values fail closed. The effective route determines the
returned platform. `auto` and `linux` ignore this test-only override, so Standards
routing remains independent. Public `test` routes always use hosted fallback labels.

The `test` route also reads `ci-test-macos`, an organization multi-select of
`test`, `typecheck`, `test-e2e` and `package`, managed through OpenTofu. Missing, null,
empty-string and empty-array values mean no extra leg. Missing event keys trigger
the properties API. Non-array declarations or unknown values fail; so does a
non-empty declaration when the effective test platform is already macOS.
Duplicates are removed and concerns use the canonical order above. A macOS shape
with a Linux `ci-test-route` override may declare a leg. Other routes ignore this
property.

`ci-test-macos-only`, a multi-select of the same concerns, lists declared macOS
concerns that the Test Gate's Linux leg skips, such as a Swift `package`. Absent,
null, empty-string and empty-array values skip nothing, and missing event keys
trigger the properties API. Every value must also be in `ci-test-macos`, so the
concern still runs on macOS; anything else fails, including any value when the
effective test platform is macOS. Other routes ignore this property.

The separate `macos-runner` always uses hosted `["macos-26"]` for public
repositories. Private repositories use `RUNNERS.macos` or the same hosted fallback.
Invalid macOS label arrays fail before any outputs.

A capability job can explicitly select `small`, `medium`, `docker`, `kvm`, `arm` or `macos`.
The explicit choice overrides auto selection. Keep existing Docker/KVM/ARM/macOS jobs on their
capability routes; they never select a CI Image. Existing bespoke labels and service topologies
remain repository-owned, not replaced by the router.

The optional boolean `inspect-image-inputs` defaults to `false`. The injected
Standards Check sets it to `true` with `route: linux`; the Test Gate and
[built-site Pages workflow](pages.md) use `route: test` with inspection enabled.
Other callers, including repository-owned `linux`/`test` jobs, keep their existing
routing and perform no image-input comparison unless they opt in. It has no effect
on `auto` or explicit capability routes.

Outputs:

- `platform`: declared `linux` or `macos` for `auto`/`linux`, effective platform for `test`; for explicit capability
  routes, `macos` for the macOS capability and `linux` otherwise.
- `shape`: the declared `ci-platform` (`linux` or `macos`) for `auto`, `linux` and `test`;
  empty for explicit capability routes, which read no properties. A `test` call can return
  `platform=linux` with `shape=macos`: the Linux leg of a macOS Shape.
- `runner`: JSON label array for `runs-on: fromJSON(...)`.
- `ci-image`: the string `true` only for a repository-specific CI Image runner; otherwise `false`.
- `image-inputs`: `changed`, `unchanged`, `unknown` or `not-checked`. Only
  `linux`/`test` calls for pull requests and merge groups inspect image inputs,
  and only when opted in and about to select a CI Image. Other calls return
  `not-checked`.
- `macos-concerns`: space-separated declared concerns in canonical order; empty on non-test routes or without a declaration.
- `macos-only-concerns`: the `ci-test-macos-only` subset in canonical order, for the Linux Test Gate leg to skip; empty on non-test routes or without a declaration.
- `macos-runner`: JSON label array for the Test Gate's macOS job, independent of the Linux runner.

## CI Image routing and fallback

`CI_IMAGE_REPOS` is an organization variable containing a JSON array of numeric
repository IDs. [`.github-private` Terraform][ci-image-terraform] owns the
variable's existence and `visibility = "all"`, not its live value
(`ignore_changes = [value]`).

`mac-dev-playbook` converges the computed set of CI Image repositories: eligible
private repositories minus those with a `[ci-image]` opt-out in
`.github/standards.toml`. It syncs the live `CI_IMAGE_REPOS` value via
`org-ops ci image-repos sync`, publishing IDs only after their runner scale
sets and CI Images are ready. `RUNNERS` remains the private owner-operated map.
The router reads both variables but writes neither.

[ci-image-terraform]: https://github.com/Rubio-Enterprises/.github-private/blob/main/terraform/ci_images.tf

Image routing requires all of:

1. A private repository in Rubio-Enterprises whose base repository ID is in
   `CI_IMAGE_REPOS`.
2. The selected job route is small or medium.
3. The selected RUNNERS value is exactly `["linux-x64-small"]` or `["linux-x64-medium"]`,
   matching the selected class. Extra label constraints are preserved as ordinary routes, never discarded.

The image label matches org-ops's inventory producer:
`ci-<ID>-<basename lowercased, each non-[a-z0-9-] replaced by '-', leading/trailing hyphens
stripped, then truncated to 40>-<size>`. Once the router selects a CI Image
label, it does not fall back to a generic runner if that label is unavailable.

Missing route keys retain the normal capability fallbacks. Linux project execution
outside a CI Image needs Docker: a selected generic `linux-x64-small` or
`linux-x64-medium` becomes the `RUNNERS.docker` route (fallback `ubuntu-latest`),
and `ubuntu-slim` becomes `ubuntu-latest`. Explicit capability routes and custom
multi-label constraints are preserved. An owner-selected hosted route stays hosted.

## Pull-request image inputs

For `linux` and `test` calls with `inspect-image-inputs: true` that would otherwise
select a CI Image, a pull request that changes image inputs selects
`RUNNERS.docker` (fallback `["ubuntu-latest"]`) and `ci-image=false`. Both injected workflows consume this one
decision. Their existing Compose branches build the checked-out pull request's Dev
Image with `just build-dev`, then run their normal Checks and Lifecycle Tasks in it.
No image is published and no tools are overlaid onto the default-branch CI Image.

This includes a macOS Shape's `linux` call: `standards-linux` runs in a Linux
image. The router still returns `platform=macos` so Standards schedules its
native leg and, on Docker, runs `just exec standards check` in the Dev Image.

A macOS Shape whose `ci-test-route` sends its Test Gate or built-site Pages job
to `small` or `medium` gets the same detection on that `test` call. Its justfile
defines `setup` only for macOS, so the caller sees `shape=macos` and uses the
Lifecycle dispatcher's `exec` mode: `just build-dev`, then each `bin/<name>.sh`
through `just exec` in the Dev Image. A CI Image runs these scripts directly
([ADR-0049](https://github.com/Rubio-Enterprises/standards/blob/main/docs/adr/0049-check-a-macos-shapes-linux-test-leg-in-its-changed-dev-image.md)).

The router uses `actions/github-script`'s automatic job token with only `contents: read`
for `GET /repos/{owner}/{repo}/compare/{base}...{head}`. The base repository is always
`context.repo`. Pull requests supply `pull_request.base.sha` and `.head.sha`;
merge groups supply `merge_group.base_sha` and `.head_sha`, spanning the whole group,
not a constituent pull request. Only full commit SHAs are accepted. The router
performs no checkout and executes no project code.

The [compare API](https://docs.github.com/en/rest/commits/commits#compare-two-commits)
returns at most 300 changed files, only on its first page. Commit pagination cannot
recover additional file names. One unpaginated request therefore suffices when
fewer than 300 files are returned, even when the commit list exceeds its 250-commit
limit. At 300 files or more the list is ambiguous: use Docker. Missing SHAs, API
errors, missing/malformed comparison data or rename metadata also use Docker with
`image-inputs=unknown`, never the stale CI Image. There is no retry. Property lookup
failures and invalid declarations still fail routing rather than inventing a platform.

Changed paths include:

- Root `image/**`, including locks and hidden sidecars. The starter copies these
  toolchain inputs into the Dev Image. `src/image/**` and `images/**` do not match.
- Files named `Dockerfile`, `Dockerfile.*` or `*.Dockerfile` at any depth. The starter's
  `compose.yaml` uses `dev.build.context: .` and `target: dev`, with the default root
  `Dockerfile`. Matching basenames also covers a dev build that selects, for example,
  `.devcontainer/Dockerfile` or `docker/Dockerfile.dev`. It conservatively includes
  documentation named `Dockerfile.md`; it does not match `Dockerfile-guide.md`.
- Compose files named `compose.yaml`, `compose.yml`, `docker-compose.yaml` or
  `docker-compose.yml`, at any depth, because they can redirect the dev build.
- `.dockerignore` and `*.dockerignore`, at any depth, because they change the build
  context, including Dockerfile-specific ignore files.

Both `filename` and `previous_filename` count for renames; added, modified and removed
inputs all count. This is a convention-based path list, not a Dockerfile dependency
parser: arbitrary source files copied by an image and unconventionally named build
files are not inferred. Such configurations need an explicit routing policy extension,
not a claim that the main image tests them.

Public repositories and private repositories outside `CI_IMAGE_REPOS` already
build through Compose on Linux and do no extra lookup. Owner-selected hosted and
custom-label routes stay unchanged. Explicit capability and `auto` callers, and
all callers without `inspect-image-inputs: true`, are unchanged. A job with
`ci-test-route=arm` already builds the pull request's Dev Image on ARM and stays
there; its separate Standards `linux` call uses Docker on an image-input change
instead of the CI Image it would otherwise select. Existing Docker
Test Gates stay Docker. Native macOS jobs do not use a Dev Image. The `macos`
route and `test` calls that resolve to native macOS never inspect image inputs;
separate native jobs retain their routing.

The router logs the effective route, image-input decision, whether it selected a
CI Image and the runner labels. It stays a Docker-free small job with no
inherited secrets. Invalid declarations fail before outputs. Renovate
image-toolchain updates use the standing
runtime policy now that both required workflows check the changed Dev Image.
Stable non-major updates, and pre-1.0 minor and patch updates, may automerge
after the existing soak; Python minor updates, majors and pre-1.0 pin and digest
updates retain their existing manual posture.

### Post-merge canary

Use `Rubio-Enterprises/org-ops` (private, ID `1277378935`, small) with its ID in
`CI_IMAGE_REPOS`. From the same fresh main, open two separate draft pull requests:

1. Append exactly `# Image-routing canary: build this pull request's Dev Image.` to
   its root `Dockerfile`. Both `standards-linux` and `test-gate-linux` must log
   `Project route: docker; CI Image: false; image inputs: changed`, run on the Docker
   route's runner (`ubuntu-latest` during the hosted initiative), and run `just build-dev`
   against the pull request checkout before their Checks or Lifecycle Scripts.
2. Append exactly `<!-- Non-image routing canary. -->` to `README.md`, without any
   image-input change. Both route calls must report `image inputs: unchanged` and
   use `ci-1277378935-org-ops-small`, with no Dev Image build.

For macOS coverage, repeat on a CI-Image-admitted macOS Shape such as
`Rubio-Enterprises/t3code-overlay`. Expect the same `standards-linux` routing
outcomes and verify that `standards-macos` still runs natively. The Docker case
must run `just exec standards check` after `just build-dev`.

Record the run URLs, head SHAs, runner names and build/Check logs. The first pair
proves routing and building, not that a new toolchain rejects code. Also use an
image-only toolchain change known to fail a Check and observe that failure inside
the newly built image. A standards pull request changing only `release-check.yml`
exercises qualification runners, not this router's consumer pull-request path.

The rejecting canary was
[aw-server-rust#284 test(ci): exercise a rejecting rust image toolchain](https://github.com/Rubio-Enterprises/aw-server-rust/pull/284),
closed unmerged after changing only `image/mise.toml` and its mise-generated lock
from Rust 1.95.0 to 1.99.1. Both routers reported Docker, `CI Image: false` and
`image inputs: changed`. At head `67e68a40bdeb005fb0b9a93faae1c927e659ac2d`:

- [standards-linux](https://github.com/Rubio-Enterprises/aw-server-rust/actions/runs/43215271409/job/131172889338)
  built the Dev Image with `rust@1.99.1`, then failed with nine
  `clippy::block_scrutinee` errors in `aw-query/src/parser.rs`. The required
  `standards` aggregate failed before merge.
- [test-gate-linux](https://github.com/Rubio-Enterprises/aw-server-rust/actions/runs/43215271589/job/131172899066)
  independently built that checkout's Dev Image with `rust@1.99.1`, then passed
  164 tests with two existing skips. A lint rejection need not fail the tests too.

This proof, not the separate App Image build, permits removal of the interim
Renovate guard. No source, workflow or lint policy changed in the canary.
