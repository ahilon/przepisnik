# Apply repository labels

Use the target project's agreed mapping and explicit user requests. A list of existing GitHub labels alone establishes no automatic mapping. Skip categories that are absent or disabled.

For type mappings, use the primary change and the project's title convention, accounting for optional scopes and breaking-change markers. Derive version labels from the actual release decision. Evaluate additional conditions independently and deduplicate names.

Check exact names with `gh label list`. Create missing labels only when the project authorizes creation within the requested publication. Preserve existing metadata. Report any required label that cannot be applied.

Pass each label with `--label` on creation. On updates, use `gh pr edit --add-label` for missing labels and `--remove-label` for obsolete members of explicitly exclusive groups. Preserve unrelated labels. Verify the resulting set with `gh pr view --json labels` and report discrepancies.
