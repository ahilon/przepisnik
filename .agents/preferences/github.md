# Przepiśnik GitHub preferences

## Branches and titles

- Verify `origin` and base `main`. Keep personal recipes and `local-artifacts/` out of commits.
- Branches use `<type>/<kebab-case-summary>` with an optional issue number. Use `feat`, `fix`, `docs`, `skill`, `workflow`, `test`, `refactor`, `perf`, `build` or `chore`.
- Use Conventional Commits for commits and PR titles, with optional scope and a breaking-change marker when applicable.
- Use ignored `local-artifacts/` or the system temporary directory for UTF-8 PR drafts.

## Publication and verification

1. Check Git author identity, GitHub account and repository permissions, `gh --version` and `uv --version`.
2. Update `[project].version` in `pyproject.toml` once per PR relative to the current base. Use the highest impact in the version rules below. Internal refactoring alone is maintenance. Reconcile follow-ups if scope or base changes.
3. Add a short effect-oriented entry to `CHANGELOG.md` including any migration requirements. Keep historical entries and leave the release date open. Run `uv sync` and inspect `uv.lock` for unintended upgrades.
4. Follow the [project-tester](../skills/project-tester/SKILL.md) procedure on the final candidate as part of approved publication. Recheck affected controls after metadata or environment changes. Isolate unrelated edits. Stop before committing on missing, incomplete or failed required checks.
5. Scan the final staged diff with the CI-pinned Gitleaks version using `gitleaks git --pre-commit --staged --config .gitleaks.toml --redact=100 --no-banner .`. Stop on findings or incomplete scans. Report redacted locations only.
6. Include the version before and after the change, verification and limitations in the PR and report. Check remote PR sanity results separately from the full AMD64/ARM64 browser suite run after merge. Local browser E2E requires separate scope.

## Pull request labels

Apply the primary label from the Conventional Commit type in the PR title,
including titles with a scope or breaking-change marker. Keep the branch and
PR title aligned with the actual change. This happens through gh during an
already-authorized PR publication or update; it adds no Actions workflow/check.

| PR type | Label |
| --- | --- |
| `fix` | `bug` |
| `skill` | `agent` |
| `test` or `tests` | `tests` |
| `feat` | `feature` |
| `docs` | `docs` |
| `chore` | `maintenance` |
| `workflow` | `workflow` |
| `build` | `build` |

`test` remains the canonical branch/commit type; `tests` is accepted as a label
mapping alias. Types not listed here have no automatic primary label. Preserve
existing labels and do not invent mappings or substitute `documentation` for
`docs`, or `enhancement` for `feature`.

Before publication, inspect `gh label list` and reuse the exact repository label.
If a mapped label is missing, creating that exact label is part of the approved
labelled publication; leave existing label names/colors/descriptions intact.
Do not add labels retroactively to unrelated PRs.

### Version label

Add exactly one of `major`, `minor`, or `patch` alongside the primary label.
Use the same bump level as the PR's product version. Use `major` for breaking
changes or explicit user direction, `minor` for compatible features, and
`patch` for compatible fixes, documentation, skills, workflows, tests, and
maintenance. For mixed changes use the highest applicable level.

For a new PR, pass the version label with `--label <version-label>` when
creating it. Pass a second `--label <mapped-label>` when a primary label is
mapped. For an existing PR, add any missing expected labels and remove any
obsolete labels from the three version labels using `gh pr edit --add-label`
and `--remove-label`. Preserve all unrelated labels.

### Agent-authored code

Add `agent` when you wrote or modified code included in the PR. Keep the primary
and version labels alongside it, for example `bug`, `patch`, and `agent` for an
agent-written fix. Use the same `agent` label once when it is also the primary
label for a `skill` PR. Merely publishing or reviewing someone else's code does
not trigger this rule.

Pass `--label agent` on PR creation or use `gh pr edit <number> --add-label agent`
when updating an existing PR that lacks it.

Repeated publication attempts reuse the PR. Verify all expected labels, including
`agent` when applicable, and confirm that exactly one version label matches the
bump with `gh pr view <number> --json url,labels,headRefOid`. Report the resulting
labels.

### Closed pull requests

The separate `.github/workflows/pr-status-labels.yml` automation manages only the
`rejected` status label. A closed, unmerged PR receives it; a reopened or merged
PR has it removed. Existing type/topic labels remain intact.

The workflow runs only on close/reopen events, reads current PR metadata instead
of trusting an old event state and never checks out or executes PR code. It is
not a merge gate. It starts handling future events once installed on the default
branch; historical closed PRs are not backfilled by this workflow.
