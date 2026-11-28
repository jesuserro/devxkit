# Read-only cross-verification contract

This checklist describes evidence to collect; it does not claim live verification.
Use when a Director needs to compare a proposed revision with CI, database and
runtime evidence. Project-specific acceptance and resource mappings remain in
the consumer repository. No DevXKit connector, credential broker or harness is
needed for this contract.

## Evidence to compare

Before collecting evidence, identify the repository, expected commit SHA,
environment and approved resource IDs. Define the expected database migration
or application contract separately: a database branch is not a Git revision.
Record each observation with UTC time, source/tool and version where available,
resource identity, expected value, observed value, result and a safe evidence
reference. Store only the minimal redacted facts needed for the comparison.

Use `match`, `mismatch`, `unverified` or `not_applicable` per comparison.
`unverified` includes unavailable tools, permission failures, missing mappings,
stale evidence and pending checks. `not_applicable` needs a project-specific
reason; it cannot conceal a missing required check. Overall readiness requires
all required comparisons to match at a sufficiently recent observation time.
Recheck moving pointers before a decision; providers do not share an atomic
snapshot. This record supports a decision and grants no mutation authority.

| Comparison | Portable question | Provider-specific evidence to obtain read-only |
|---|---|---|
| Git revision → CI | Did required checks pass for this exact revision and base? | GitHub repository, PR HEAD/base, required checks/rules, check-run conclusions and status contexts, run IDs/URLs and SHAs. Include merge-queue/test-merge SHA mapping if applicable. |
| Expected database → actual database | Is this the intended environment, with the expected migration/contract? | Neon project, branch ID, database and role; connection target mapping; approved bounded migration/version or metadata reads. A matching branch name alone is insufficient. |
| Git revision → deployment | Was the expected source built, and is that deployment serving the intended environment? | Vercel team/project, deployment ID, source SHA or provenance, target environment, build state and current alias/domain assignment. |
| Deployment → database | Does the deployed environment use the verified database target? | Approved redacted resource binding metadata, or a project-owned safe runtime identity/version endpoint. Never retrieve environment secret values to prove the mapping. |
| Runtime → expected behavior | Does a scoped read-only smoke observation agree with the recorded deployment? | Safe HTTP response/version marker for the exact deployment URL and, separately, the serving domain; record protection/caching limitations. HTTP 200 alone proves neither revision nor database identity. |

GitHub status contexts and check runs are separate surfaces. A green combined
status does not establish that every repository-required check completed; check
required names, producers and skipped/neutral behavior against project rules.
See GitHub's [commit statuses](https://docs.github.com/en/rest/commits/statuses)
and [check runs](https://docs.github.com/en/rest/checks/runs) references.

Neon branches can diverge independently of code. Confirm branch ID and database
before checking the project's approved migration/version facts. Use a
least-privileged read-only role and a read-only transaction with bounded query
limits/timeouts. Read-only SQL still needs review: do not call arbitrary
functions or dump application rows, schemas, DSNs or credentials into a shared
report. If a connector cannot enforce the required read-only scope, leave this
comparison unverified. See [Neon branches](https://neon.com/docs/manage/branches)
and PostgreSQL's [transaction modes](https://www.postgresql.org/docs/current/sql-set-transaction.html).

For Vercel, distinguish a build being ready from its assignment to the intended
production or preview domain. A deployment can lack Git provenance; require an
approved artifact-to-revision mapping in that case. Do not infer current serving
state from an old build URL. See [deployment inspection](https://vercel.com/docs/rest-api/deployments/get-a-deployment-by-id-or-url)
and [deployment environments and management](https://vercel.com/docs/deployments).

Cloudflare Workers is optional: compare account/Worker/environment, version IDs,
active deployment and traffic percentages, then routes/domains. An uploaded
version need not serve traffic, and a rollout can serve multiple versions.
Associated storage state is separate. Use the same comparison record, with the
provider's [versions and deployments](https://developers.cloudflare.com/workers/versions-and-deployments/)
model; do not assume Vercel field semantics apply.

## Director and worker boundary

The portable part is resource identity, provenance, comparison, freshness and
explicit uncertainty. Authentication, pagination, provider fields, SQL execution
and alias/traffic resolution are connector-specific. Prefer existing authorized
connectors or native read-only tools; inspect their current capabilities rather
than prescribing tool names that may not exist in a worker.

Connectors may exist only in ChatGPT Director. A Codex worker can return local
revision/test evidence and a list of unresolved comparisons. The Director then
collects scoped external observations and records the differences. Do not copy
tokens to the worker, install an integration, broaden access, or fabricate
external passes to complete the checklist. Resource IDs and redacted evidence
belong in a task report; project bindings belong in project configuration, not
in a portable skill or this document.

## Decision example

For a proposed SHA A, CI may match A while the production domain still serves
B. That is a deployment mismatch even when both builds are green. If the Neon
branch is reachable but its migration version or deployment binding is unknown,
those comparisons remain unverified. Report each difference and the next
read-only observation needed. Do not repair it by deploying, promoting,
restarting CI, migrating, creating a database branch or changing configuration.

Provider-backed acceptance remains a Director gate for an explicitly scoped
consumer task. Verify provider documentation and available connector capabilities
when collecting evidence; this checklist does not record a tenant audit.
