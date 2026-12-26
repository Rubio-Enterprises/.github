# Cancel orphaned runs

Call this workflow from the default branch to stop obsolete pull request checks
when GitHub deletes a branch. It uses only the caller's automatic token on the
small route. It does not check out code or need an App or inherited secrets.

## Caller

Create `.github/workflows/cancel-orphaned-runs.yml`:

```yaml
name: Cancel orphaned runs
"on": [delete]
permissions:
  actions: write
  pull-requests: read
jobs:
  cleanup:
    uses: Rubio-Enterprises/.github/.github/workflows/cancel-orphaned-runs.yml@main
```

In a Standards Repository, add this entry to `.github/standards.toml`:

```toml
[workflows."cancel-orphaned-runs.yml"]
reason = "Cancel obsolete validation after a closed pull request branch is deleted"
```

By default only injected Standards and Test Gate runs qualify. To include
repository workflows, add a comma-separated list of plain filenames under the
calling job. Audit each workflow first: it must only validate on pull requests,
never publish, promote or deploy. The caller owns this guarantee. Cancellation
stops the entire run, including any nested calls.

```yaml
    with:
      validation-workflows: image.yml, validate.yml
```

## Limits

- Branch deletions only. Closing a PR and retaining its branch sends no signal.
  Tag deletions, the default branch and non-`pull_request` runs are excluded.
- A merged pull request keeps its Standards, Test Gate and `image.yml` runs: they
  are often the only test of what was merged. Its other listed workflows, and
  every run of a pull request closed without merging, are cancelled.
- Only queued and in-progress runs qualify. The workflow skips forks, ambiguous
  branch history and superseded commits. When deletion clears the run's PR link,
  the workflow still requires exactly one PR spanning run creation, in the same
  repository with the same branch and final head SHA.
- Before each request it checks for open PRs sharing the commit or branch
  (including a dependent base), then reads the closed PR and active run again.
  GitHub offers no atomic check-and-cancel: a last-second reopen can race.
- Ordinary cancellation is a request, not confirmation. No force cancellation
  or retry follows. API errors fail the job. Unfinished PR evidence may be lost,
  so default-branch verification may need to run again.
