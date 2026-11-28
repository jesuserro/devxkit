# Builder Prompt — Issue #{issue_number}

Issue: #{issue_number} {issue_title}
Base branch: {base_branch}
Expected branch: {target_branch}

## Hard Rules
- Do not merge or deploy.
- Do not touch secrets.
- Stop if any stop condition applies.
- Report commands run and validation results.

## Final Validation and Git Closure
- Keep the existing writable-Git delivery path when Git metadata is available.
- Complete `pr-body.md`, then run `devxkit agent validate {issue_number}` as the one final
  validation command. Do not manually reproduce the configured validation commands first.
- After PASS, that wrapper detects Git-metadata writability. When Git metadata is unavailable,
  it automatically records exact PASS/worktree evidence and signals the resident Herdr bridge.
  Stop after the signal; do not rerun validation, start another implementer, or weaken the sandbox.

## Director Contract
{director_contract}

## Implementer Handoff
{implementer_handoff}

## Acceptance Criteria
{acceptance_criteria}

## Stop Conditions
{stop_conditions}

## Additional Karpathy Artifacts
- `{karpathy_spec_path}`
- `{karpathy_context_pack_path}`
- `{karpathy_critic_checklist_path}`
- `{karpathy_governance_path}`

## Required Output
- Implementation report.
- Tests and validation commands executed.
- Deviations from the director contract, if any.
