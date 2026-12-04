# DevXKit v1.18.0 bounded local CI handoff

The [parallel contract](../local-ci.md#bounded-parallel-full-runs) applies to
`devxkit ci plan --parallel` and `devxkit ci run --parallel --expected-head SHA`.
The Director records the release SHA, exact-revision validation, and wheel
gate after integration.

## WSK Capacity

Keep the existing Capacity layout. Run `devxkit ci observe --limit 10` in the
registered worktree as the same user and on the same core as the runner. Pass
`--evidence-dir` if the writer uses a custom private evidence base. Support
both the v1 and [v2 observation schema](../../src/devxkit/ci/schemas/observation.schema.v2.json).
The [v2 snapshot](../examples/local-ci-observation.v2.json) has two concurrently
running rows and one row waiting on a resource.

- Use the existing worktree, run and step identifiers to update rows. Show
  execution mode and use `step_id` as the parallel step label when present.
  Render all concurrent entries from `active[].steps` and retain launch,
  stopping, interrupted, and unknown process evidence.
- Display dependency, resource and slot waits in the existing step detail
  area. Keep elapsed wall, aggregate execution and reused work distinct.
  Leave null values unavailable. Label the DAG estimate by its dependency
  scope and keep observed critical path and hosted billing fields unavailable
  where the snapshot does.
- Surface unknown cleanup as HOLD for the worktree with its run reference.
  Keep receipts and logs private. Gate acceptance continues to come from
  `ci status` and configured delivery gates.

## JEC adoption example

Keep the 15 commands from the [JEC contract at 93a37c70](https://github.com/jesuserro/jesuserro.com/blob/93a37c70ce5538907fa2a2348026a4880279c6b5/.project.toml).
Use the table below to review graph rows. Map the row number to `index`, the ID
to `id`, and dependency IDs to `needs`. Start with global capacity one and
groups and resources at capacity one. Audit every shared reader, writer,
port, fixture and external service before raising bounds. Dependencies point
to earlier rows so capacity one preserves current command order. No JEC files
are part of this handoff.

| Index | Step ID and existing obligation | Needs | Group | Suggested exclusive resources |
| --- | --- | --- | --- | --- |
| 1 | `node-install` runs `npm ci` | — | node | node-state |
| 2 | `node-tests` runs `NEON_LAB_PG18_REQUIRED=1 npm test` | node-install | integration | node-state, docker, postgres, ports, fixtures |
| 3 | `adapter-tsc` checks the Neon Lab adapter TypeScript project | node-tests | node | node-state |
| 4 | `projection-verify` verifies canonical reviews and PWE projections | node-tests | node | node-state, fixtures |
| 5 | `astro-check` runs `npm run check` | node-tests | node | node-state, astro-generated |
| 6 | `astro-build` runs `npm run build` | astro-check | node | node-state, astro-generated |
| 7 | `artifact-smokes` runs the full 11-smoke command | astro-build | browser | node-state, astro-generated, fixtures |
| 8 | `playwright` runs the existing render gate with its private downloads and allocated port | astro-build | browser | node-state, astro-generated, docker, ports, fixtures |
| 9 | `python-sync` runs the existing npm wrapper for `uv sync --locked` | node-tests | python | node-state, python-env |
| 10 | `python-lint` runs `npm run py:lint` | python-sync | python | node-state, python-env |
| 11 | `python-ty` runs `npm run py:ty` | python-sync | python | node-state, python-env |
| 12 | `python-typecheck` runs `npm run py:typecheck` | python-sync | python | node-state, python-env |
| 13 | `liquibase-image` builds the existing tagged Docker image | node-tests | integration | docker, changelog-modes |
| 14 | `control-plane-integration` runs the existing required pytest suites and restores Liquibase modes | python-sync, liquibase-image | integration | python-env, docker, postgres, ports, fixtures, changelog-modes |
| 15 | `canonical-ci` runs `scripts/local-ci-canonical.sh` | control-plane-integration, node-install, liquibase-image | integration | node-state, docker, postgres, ports, fixtures, changelog-modes |

The worktree must remain Git-clean throughout the parallel run. Confirm that
the temporary permission changes in gates 14 and 15 do not alter Git-visible
file modes, and that cleanup is reliable. A mutex does not exempt a step from
drift checks or supervise external Docker or PostgreSQL services.

The dependencies on `node-tests` conservatively preserve its position as
an early barrier. JEC should confirm gate 2's actual image, fixture, Python,
and network dependencies before relaxing it. If gate 2 consumes the image
from gate 13, JEC needs to validate the upstream order in its own contract.
Gates 14 and 15 both temporarily change changelog permissions. The explicit
dependency and capacity-one `changelog-modes` protect them from overlapping,
and the image build claims the same resource as a reader. Audit any additional
changelog readers before allowing overlap. Astro check and build share the
generated-state resource, and both artifact consumers require build. Verify
shared caches, implicit fixture files, ports, image tags, and any PostgreSQL
state outside the worktree independently. Treat npm caches as part of
`node-state`, uv caches as part of `python-env`, and Docker build caches
as part of `docker` until JEC verifies isolation. PG18/PG19 architecture and
shared or dedicated database fixture decisions belong to JEC. The table
does not establish that fixture isolation is safe.

Preview at the exact revision and verify all 15 IDs, command indices, and
constraints before running. Record a sequential full receipt first. Compare
fresh full receipts from the same commit, runtime and worktree, with
alternating execution order and the same cache and service preparation.
Review both wall and executed-step seconds. Keep hosted PR and main checks
during validation. The supplied 22m46s baseline, 13–15m intermediate target,
and 10m aspirational target are inputs to JEC's own experiment.

## Synthetic comparison

The [benchmark](../examples/local-ci-parallel-benchmark.py) runs six identical
0.45-second sleep obligations on a single clean synthetic commit. It executes
three sequential/parallel pairs with alternating order. The graph has a join,
a global limit of three, a group limit of two and an exclusive resource.
Run it with the v1.18 Python environment from the repository root.

```sh
PYTHONPATH="$PWD/src" python docs/examples/local-ci-parallel-benchmark.py
```

| Mode | Wall median (s) | Executed-step median (s) |
| --- | ---: | ---: |
| Sequential | 2.947 | 2.812 |
| Parallel | 1.466 | 2.756 |

Measured on the implementation worker using synthetic commit
`cbc6c8ea0083099fda4065ecc502e58a8d773f21`. Controller overhead and process
exit detection contribute to these measurements. The experiment measures
local sleep overlap. JEC throughput and hosted billing require their own
evidence.
