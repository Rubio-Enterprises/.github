# App Image release tagger

- **Status:** Implemented in `.github/workflows/tag-app-image.yml` and `scripts/next-app-image-tag.py`
- **Caller:** a repository that wraps or forks another application and publishes its App Image from a
  tag push, on a weekly schedule

## Purpose

Renovate merges updates into these repositories by itself, but their images publish only from a tag,
and nobody was told when one was missing. This workflow pushes the next tag when the image is due one.
The tag then starts the repository's own `image.yml`, which builds, tests and publishes the image
([App Image pipeline](app-image-pipeline.md)).

release-please does not fit here: these versions are another project's version plus a build number
(`v0.33.1.post20`, `v0.2.0-rubio.6`), and dependency-only changes must publish too. A repository with
versions of its own uses [release-please](release-please.md).

## Interface

```yaml
name: tag-image
"on":
  schedule:
    - cron: "0 10 * * 2"
  workflow_dispatch:
permissions:
  contents: read
jobs:
  tag:
    permissions:
      actions: read
      contents: read
    uses: Rubio-Enterprises/.github/.github/workflows/tag-app-image.yml@main
    with:
      version-file: pyproject.toml
      version-pattern: '^version = "([^"]+)"$'
      counter: "-rubio."
    secrets: inherit
```

| Input | Meaning |
| --- | --- |
| `version-file`, `version-pattern` | The version the tag is built on: the one value the pattern's group finds in the file (Python regular expression, multi-line) |
| `upstream-repository` | Instead of a file, the newest `vX.Y.Z` release of this public GitHub repository that `main` contains. For forks that share history with upstream |
| `tag-prefix` | Text before the version. Default `v` |
| `counter` | Text between the version and the build number, such as `.post`. Empty: the tag is the prefix and the version |
| `publish-on` | `change` (default): a file that reaches the image changed since the nearest earlier tag. `version`: the version has no tag yet |
| `ignore-paths` | Shell patterns of files that never reach the image (`*` also matches a slash). A `Dockerfile` whose only change is the digest of the standards base or runner image does not count either |

The output `tag` is the pushed tag, or empty.

## Behavior

1. Runs on `main` only. It reads files and git objects and runs no repository code.
2. The next number is one above the highest already used for that version, or 1. Existing tags are never moved.
3. A `rubio-release-please` App token pushes the tag at the commit the run started on. The organization's
   tag protection lets only that App and the owner create tags, and an App token, unlike `GITHUB_TOKEN`,
   starts the workflows that listen for tags.
4. A scheduled run then fails when a workflow of the earlier tag failed. GitHub emails a failed scheduled
   run to whoever last changed its schedule; a failed tag run by itself reaches nobody.

A person can still push a tag by hand. The next run counts on from it.
