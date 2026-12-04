# v1.17.0 local CI observability handoff

For the parallel runner and v2 snapshot, see the [v1.18 handoff](ci-parallel-handoff.md).

The integration contract is [local CI observability](../ci-observability.md).
Use the [v1 schema](../../src/devxkit/ci/schemas/observation.schema.v1.json)
and [snapshot fixture](../examples/local-ci-observation.v1.json). The Director
will record the release SHA and exact-revision validation after integration.

## WSK Capacity

Integrate in the existing Capacity presentation and preserve its approved
layout. Run `devxkit ci observe --limit 10` in the exact registered worktree
on its WSL Core as the receipt owner. Supply the same private evidence base
when the runner uses a custom location. Retain the selected worktree and
refresh the read-only snapshot while Capacity is visible. Several `active`
runs may be visible across separate invocation receipts, and the newest
`current` receipt can be historical while an earlier run is active.

Use worktree, run and step IDs to update existing rows. Render launch and
verified execution, interrupted with or without a live child, and unknown
process evidence distinctly. Treat null wait, critical path and hosted fields
as unavailable. Keep receipt and log references private when rendering or
exporting data. The fixture shows a live run with one active step and one
completed step. Gate status continues to come from the established gate
commands.

## JEC adoption

Run the committed full validation contract in the clean assigned worktree
and snapshot it with `devxkit ci observe`. Repeat in the same worktree and
runtime scope after each change. Record the revision, run IDs and comparison
result. Evaluate a possible intermediate wall target with
`devxkit ci observe --wall-budget-seconds 900`. Compare wall time and executed
step seconds independently. Collect hosted job duration and billed minutes or
cost from their respective independent sources when available.

The reported JEC local baseline is 22m46s. The intermediate target is 13–15m
and the later target is 10m. These figures are adoption inputs. JEC should
collect new comparable full receipts to measure any improvement. The fixture
uses synthetic values.
