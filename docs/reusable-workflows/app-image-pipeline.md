# App Image pipeline

`app-image-pipeline.yml` takes one App Image from source to published tag: **build once, test that exact
digest, promote it by retagging**. Nothing is rebuilt at release, so the bytes a job tested are the bytes
that carry the version tag. A pull request runs every step except the promotion. The decision and the
alternatives are standards ADR 0044 (`docs/adr/0044-build-once-test-promote-app-images.md`).

A Candidate Image is an App Image pushed to a temporary tag (`candidate-<run>-<attempt>-<12 hex>`) so that the
test job, on another runner, can pull and test it. To promote is to give the tested Candidate Image its final tags,
by digest, in the same package.

## The tiers

| Tier | Job | Runs on | Holds | What it checks |
| --- | --- | --- | --- | --- |
| Build | `build` (the [builder](app-image.md)) | image Scale Set, or the heavy one with [`heavy-build`](#heavy-builds) | OIDC token, GHCR write | One candidate on the Build Service (amd64). Attestations (SLSA provenance, SBOM) when the run will publish |
| **T1** structure | inside `build` | the `build` job's runner | staging credential only | Non-root `USER`; a `HEALTHCHECK` when the image is a server; the `source` and `revision` labels; a secret scan of layers and configuration; a vulnerability report. It reads the staged image **before anything reaches GHCR**: a failing image is never pushed |
| **T2** smoke | `smoke-and-test`, first | `docker` route (`linux-x64-large`) | `contents: read` and `packages: read`; a checkout only when `smoke-files` is set, and nothing from it runs | A server starts and reports healthy, and no process runs as root. A command-line tool runs its `smoke-command` and exits 0 |
| **T3** functional | `smoke-and-test`, after T2 passed | the same runner | `contents: read`, `packages: read` | `just test-image`, with `IMAGE` set to the candidate (`image@digest`) |
| Promote | `promote` (the builder's promote job) | small route | GHCR write, no OIDC token | `imagetools create` of the tested digest under the final tags |

T1 and T2 are always on. T3 is mandatory: the repository defines a `bin/test-image.sh` script and `test-image` recipe, and the test
fails with an instruction when it does not. What it tests is the repository's choice: its main purpose,
against fakes or a compose stack, with no production secrets. There is no minimum test count and no JUnit
requirement. Pull requests that change only documentation skip every image job (`ignore-paths`).

The vulnerability report lists fixable HIGH and CRITICAL findings in the job summary and never fails the
build. `block-vulnerabilities: true` fails it on a fixable CRITICAL; the default turns on once a baseline
exists. A secret finding always fails: only the rule, file and lines are logged, never the match.

### Two tests on one runner

T2 and T3 share the job `smoke-and-test`, shown as **Smoke and test**: a pair of jobs started two large runners and
downloaded the image twice.

- **Which one failed:** the job's error annotation is titled `Smoke failed` or `Test failed`, and the failed step's
  name starts with `Smoke:` or `Test:`.
- **Test does not run when Smoke failed.** An image that does not start has nothing to test, and the runner is free
  for the next job. It also keeps the Smoke result out of reach: repository code only ever starts after Smoke passed.
- **Before repository code starts**, Smoke has removed its container, that container's volumes and its registry login,
  or it fails.
- **Promotion** needs the job's result and both tests' outcomes to be `success`. A skipped test does not count, and
  neither does a job that GitHub ended at its time limit or after too long in the queue: that one is `cancelled` in
  `needs`, which `!cancelled() && !failure()` lets through.
- **Time limit:** each test keeps the whole `test-timeout-minutes`. Smoke, the set-up (`just build-dev && just setup`) and
  `just test-image` each stop at that value, as a failed step, and the job stops at twice the value. So a pair that
  fitted two jobs fits this one.

## Calling it

Write `.github/workflows/image.yml` like the example below. It runs on pull requests itself, so its jobs
appear on the pull request, and the Test Gate's `image` job waits for that run: a failed pipeline fails the
required `test-gate` ([Test Gate](../test-gate.md#app-image-pipeline), standards ADR 0044). The Test Gate
cannot call the file, because a ruleset workflow's `uses:` resolves only in this repository. Tags and releases
run it on their own. A pull request trigger with `paths` or other filters is allowed: when it selects no run,
the Test Gate has nothing to wait for.

```yaml
# .github/workflows/image.yml
name: image
"on":
  pull_request:
  push:
    tags: ["v*"]
  workflow_dispatch:
permissions: {}
jobs:
  image:
    permissions:
      contents: read
      packages: write
      id-token: write
    uses: Rubio-Enterprises/.github/.github/workflows/app-image-pipeline.yml@main
    with:
      publish: ${{ github.event_name == 'push' }}
      tags: |
        type=semver,pattern={{version}}
        type=sha,prefix=sha-,format=short
```

**Every calling job grants `contents: read`, `packages: write` and `id-token: write`, pull requests
included.** A called workflow whose job asks for more than its caller grants fails the caller at startup,
even if the job is skipped. Inside the pipeline only `build` and `promote` ask for `id-token`.

| Input | Meaning |
| --- | --- |
| `publish` | Promote the tested candidate to the final tags. Pass `false` on a pull request |
| `tags`, `flavor`, `labels` | `docker/metadata-action` rules. `tags` is required when `publish` is true |
| `image-name` | `ghcr.io/<owner>/<repo>` (the default) or `ghcr.io/<owner>/<repo>/<name>`. Any other name is refused |
| `moving-tags` | Exact tags allowed to move (a branch channel such as `main`). Every other existing tag is **never overwritten**; `latest` is **never published** |
| `smoke-command` | A command-line tool's arguments for its entrypoint (for example `--version`). Empty means a server, which must declare a `HEALTHCHECK` |
| `smoke-env`, `smoke-timeout-seconds` | `NAME=value` lines (no secrets) a server needs to start, and how long it has to become healthy (default 120) |
| `smoke-files` | Files a server reads at startup, one `<path in the repository>:<absolute path in the container>` per line (no secrets). Each is bind-mounted read-only into the smoke container |
| `block-vulnerabilities` | Fail on a fixable CRITICAL |
| `ignore-paths` | Shell patterns, one per line; a pull request whose every change matches skips the image jobs. Default `*.md`, `docs/*`, `LICENSE` (`*` also matches a slash) |
| `arch` | `amd64` (default, the Build Service) or `arm64` (native build, below) |
| `heavy-build` | Build on the heavy image pool, which runs at most two builds at a time. Set it when the build's steps hold more than about 1.5 GiB in BuildKit ([below](#heavy-builds)). Default `false` |
| `context`, `file`, `target`, `build-args` | The build. `build-args` may carry the version a release image bakes in: the candidate is built in the publishing run |
| `test-timeout-minutes` | Minutes for each of the two image tests, a whole number (default 30). Their shared job stops at twice the value ([above](#two-tests-on-one-runner)) |
| `ref`, `submodules`, `timeout-minutes` | As named. `timeout-minutes` is the build's |

A server that refuses to start without a configuration file passes it as a smoke file, with a placeholder
value rather than a credential (the file is read from the checkout, never from the image):

```yaml
      smoke-files: |
        ci/config.json:/etc/app/config.json
        ci/gateway-token:/etc/app/gateway-token
```

A listed file must be a regular file in the repository (no symlink, no path outside it); the job checks the
repository out for Smoke with `persist-credentials: false`, and Smoke runs nothing from it. The files are mounted for a
command-line tool's `smoke-command` too.

Outputs: `image` (the published `image@digest` of a publishing run, otherwise the tested candidate's),
`digest`, `version`, `tags`.

### What `test-image` receives

`IMAGE` is the candidate, `ghcr.io/<owner>/<package>@sha256:<digest>`, already pulled onto the runner by
digest, and `IMAGE_NAME` is the same without the digest. The candidate pull uses a temporary credential; the dev-image build logs in for the internal base. A repository with several images calls the pipeline once per image; the one task receives each
image in turn, so it tells them apart by `IMAGE_NAME`. After Smoke, the job runs `just build-dev` and `just setup` first, as the Test
Gate does.

`bin/test-image.sh` runs the candidate against its fakes. Its recipe dispatches
through Compose, and the repository passes `IMAGE` and `IMAGE_NAME` into its dev
service. Repositories whose image tests use Docker mount the host socket there.

## Heavy builds

Every amd64 build runs on the Build Service's one BuildKit daemon, and its memory limit covers all the builds
running at that moment. Several memory-heavy builds overlapping on the image pool have exceeded it, which kills
the daemon. `heavy-build: true` sends the `build` job to the heavy image Scale Set instead (`RUNNERS.imagexl`,
falling back to `linux-x64-imagexl`, with no hosted fallback), which runs **at most two builds at a time**.

Set it for an image whose build steps hold more than about 1.5 GiB in BuildKit, such as a large compile or
bundle step. Leave it off otherwise: a build there waits for one of two slots, and an ordinary build gains
nothing from it.

```yaml
    uses: Rubio-Enterprises/.github/.github/workflows/app-image-pipeline.yml@main
    with:
      heavy-build: true
```

Only the `build` job moves: the `smoke-and-test` and `promote` jobs keep their routes, and the same builder, checks
and certificate apply. With the default every job runs where it did before the input existed. The input does
nothing for `arch: arm64`, which does not use the Build Service.

## arm64

The Build Service is amd64. `arch: arm64` builds the same candidate natively on the arm pool
(`RUNNERS.arm`, `linux-arm64`), with no emulation: `docker/build-push-action` pushes the candidate to GHCR
straight from the job, which holds `packages: write` but no OIDC token, so the Private CA is not involved.
T1 then reads the candidate from GHCR in a separate small-pool job that holds no repository code
(`structure-arm64`). T2 and T3 share one runner of the arm pool, and promotion is the same retag, which is
architecture-neutral. Its candidate is pushed before T1, so a
failing image leaves a candidate behind until prune deletes it.

## Why the jobs are split

Repository code runs in exactly one job, `smoke-and-test`, and only after its Smoke steps passed. That job holds read
access only: it cannot publish, build on the Build Service or mint a certificate. The job that holds the certificate and the registry credentials
(`build`) runs only this repository's central actions and pinned third-party actions; repository files reach
it as build-context data. T2 runs the image and nothing else. Promotion holds only the GHCR token.

## Candidates, attestations and prune

A candidate built for a publishing run is an index: the image, an SLSA provenance manifest and an SBOM
manifest. Promotion retags that index, so the published digest, attestations included, is the tested
digest. Retagging adds tags to the same version: GHCR cannot remove a tag, so a promoted version keeps its
`candidate-…` tag beside the final ones, which is harmless and tells you which run built it.

Every candidate build deletes candidates older than 24 hours from the same package, together with each
stale index's untagged child versions. A version that also carries a final tag is never touched, nor are
its children. Deleting needs the repository to hold the **Admin** role on the package (Manage Actions
access); with Write, pushes work and deletes only warn.

## Validation boundary

`tests/test_app_image_pipeline.py` pins the job graph, permissions and the place repository code may run. It also runs
the steps of `smoke-and-test` with the real scripts and stubs of `docker` and `just`, and evaluates the promotion
condition for a failed, timed-out, cancelled and skipped test.
`tests/test_app_image.py` runs the scripts against stubs of the tools they call. Functional runs on
2026-11-03 used the real scripts and the pinned Trivy against BuildKit v0.34.1, a TLS registry and a
stand-in aliased `ghcr.io`: an attested candidate built, structure-checked (a root image, a missing
`HEALTHCHECK` and a leaked token each failed, with the match never printed), copied, and promoted with the
digest, both children and no `sha256-…` referrers tag intact, and a stale candidate's children found and
deleted through `imagetools inspect --raw`. The Private CA exchange, GHCR's package deletion and a real
`test-image` run are the canary's gates.
