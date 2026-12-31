# Koru-inspired ECS/store kernels

This suite ports the useful ECS/store workload shapes from Koru's `ecs-store`
board into portable Hirsel. The donor revision is pinned to Koru
[`67a2c9cd196c0033ef9c668aa6db018753dabb94`](https://github.com/korulang/koru-benchmarks/tree/67a2c9cd196c0033ef9c668aa6db018753dabb94/suites/ecs-store).
Koru source is not vendored. Hirsel implementations are in `columns.hirsel`,
`matrix.hirsel`, and `controls.hirsel`, with a C17 peer in `peer.c`.

## Workload families

- `simple-iter-{f32,f64}` and `simple-iter-1col-{f32,f64}` update three or one
  dense component columns. The width pair isolates scalar-width and copy costs.
- `simple-insert-{f32,f64}` inserts 10,000 rows into a 25-column flattened
  Transform/Position/Rotation/Velocity layout.
- `heavy-compute-{f32,f64}` performs factored 4x4 inverse arithmetic over 1,000
  rows. The determinant is computed once per row and staging columns are copied
  back, matching Koru's fold candidate.
- `fragmented-iter-{f32,f64}` walks 26 independent 20-row stores. This is an
  explicitly labelled arena-style control because Hirsel has no archetype
  migration tax.
- `add-remove-{i32,i64}` toggles component presence and consumes every
  generation, guarding the result with a final checksum.
- `rf-sweeps-{1,2,4,8}`, `rf-fused-{1,2,4,8}`, and
  `rf-stripe-{1,2,4,8}` preserve separate, folded, and scheduled traversal
  variants from Koru's rule-fusion curve.
- `layout-aos` and `layout-soa` compare interleaved rows with independent
  columns. `sparse-mask` and `sparse-index` compare a branch mask with an
  index view. `churn` exercises dense-set replacement and liveness.

Every row emits JSON with an exact checksum over final component state, a
positive work count, and timed kernel nanoseconds. The laws check determinant,
layout, scheduling, and dense-set invariants. `workload.json` repeats the
checksum and work-count oracles for the portable benchmark runner. Each row
has an explicit `variant` of `faithful`, `fold`, `arena`, `parallel`, or
`hoisted` so optimization experiments remain separately attributable.

## Reproduce

```sh
hirsel test . --all --locked
make check HIRSEL=hirsel
make measure HIRSEL=hirsel
```

`make check` runs all 29 rows against the C peer and requires checksum and
work-count parity. For mining, pin CPUs and interleave A/B runs. Capture
`instructions:u` and `cycles:u` counters from the harness, and retain the
Hirsel revision, peer compiler, CPU affinity, input sizes, and host load with
any receipt. The checksum and work count are the admission oracle. A timed
result with a missing oracle or counter receipt is incomplete evidence.

## Compiler probes

The most promising comparisons are dense versus sparse traversal, folded rule
fusion versus repeated sweeps, the factored matrix recurrence, and SoA versus
AoS. Inspect emitted assembly before timing. Improvements should remove bounds
checks, row-resolution work, recurrence overhead, or copies while preserving
all exact oracles.
