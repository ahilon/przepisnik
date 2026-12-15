---
name: project-github
description: Prepare, create, or update GitHub pull requests with the required files and release metadata. Use for PR publication, review feedback and developer handoff, or an authorized merge.
---

# Project GitHub

Use Git for local operations and GitHub CLI (`gh`) for publication. Start with the project's instructions, PR template, release convention and documented verification commands. Verify the target repository and, before writing to GitHub, verify the authenticated account and base branch. Keep credentials and local data out of staged changes and output.

Select the mode requested by the user. An accepted implementation plan covers branch preparation when the project workflow provides for it. A request to create or update a PR authorizes the agreed commit, push and PR publication. Read-only inspection and drafts authorize no mutations. Merge, deployments and releases each require their own authorization.

## Repository preferences

Before choosing a branch or publishing, read `.agents/preferences/github.md` if present at the target worktree root (`git rev-parse --show-toplevel`). Resolve project paths from that root and bundled references from this skill. Recheck settings after a base update or worktree change.

Follow applicable project instructions and documented conventions for unspecified settings. Without an agreed rule, skip automatic labels, version bumps and generated release files. Report missing required configuration before publication. Preferences never grant permission to publish, merge or change remote settings.

## Prepare a branch

Follow [branch preparation](references/git-preparation.md). Report the branch, base SHA and whether any snapshot was needed. Stop at the requested phase boundary.

## Publish a pull request

1. Confirm the agreed files, target base and requested publication scope. Refresh branch state using the preparation procedure. Reuse an open PR only when its head repository, head branch and base match the task. Use the target project's branch, commit and title conventions.
2. Include the files required by the change and the project's instructions, such as tests, docs, migrations or generated artifacts. Follow the project's release convention. When versioning per PR, compare with the current base and apply the configured bump once. Update the changelog only when the project convention requires it. Refresh the lockfile with the project tool when version metadata affects it. Reconcile existing changelog entries and version changes on follow-up commits, recalculating the bump only if the scope or base requires it.
3. Verify the final candidate with the project's documented local checks. Reuse results only when they cover the final files, lockfile and relevant environment. Keep implementation and test repairs within their authorized phase. Stage only agreed files and scan the staged diff when secret scanning is configured. Stop before committing or publishing on failed or incomplete required local verification.
4. Commit and push the verified task branch within the requested scope. Never push directly to a protected base. Use an ignored or temporary directory for drafts. Pass a UTF-8 PR body file to `gh pr create --body-file` or `gh pr edit --body-file`. Include the change, impact, version if applicable, and actual verification results. Check for an existing PR before creation and recheck remote state before retrying an ambiguous push or PR creation. Never use `gh pr create --dry-run` as a read-only preview.
5. For configured or requested labels, follow [label handling](references/pr-labels.md) during creation or update. Report the PR URL, head SHA, labels, verification and remote check state. Use `gh pr view --json url,headRefOid,labels,statusCheckRollup` and `gh pr checks`. Report pending, missing and failed checks distinctly. For a blocked publication, identify the completed steps, blocker and remaining work.

## Collect review feedback and hand it off

When asked to retrieve review comments or hand them to the developer, follow [review feedback](references/review-feedback.md). This mode reads the PR and prepares an implementation brief. Use the existing developer session or handoff channel when the user has authorized it. Otherwise return the brief in the current conversation.

## Merge a pull request

Follow [the merge procedure](references/merge.md) only after the user authorizes merging the identified PR.
