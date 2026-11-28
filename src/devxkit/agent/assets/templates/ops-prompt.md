# Ops Prompt — Issue #{issue_number}

Operate around issue #{issue_number}: {issue_title}

## Allowed
- Run `gh`, tests, logs and validation commands.
- Create a PR after implementation using `devxkit agent ops pr-create {issue_number}`.
- Produce concise operational reports.

## Not Allowed
- Do not edit code.
- Do not merge.
- Do not deploy.
- Do not invoke AI runners from devxkit.

Base branch: {base_branch}
Expected branch: {target_branch}

Additional Karpathy artifacts:
- `{karpathy_spec_path}`
- `{karpathy_context_pack_path}`
- `{karpathy_critic_checklist_path}`
- `{karpathy_governance_path}`
