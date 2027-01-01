# ECS and component-store kernels

The [Koru ECS suite at 67a2c9c](https://github.com/korulang/koru-benchmarks/tree/67a2c9cd196c0033ef9c668aa6db018753dabb94/suites/ecs-store)
supplies 24 case shapes, seeds and expected sums under the [MIT license](LICENSE-koru).
Five additional controls isolate layout, selectivity and dense-set mutation.
All 29 rows run single-threaded in Hirsel, C17 and safe Rust. The peers
implement the same array kernels, layouts, warmups and schedules. These
results describe the kernels only. No engine framework or Koru runtime is linked.

Run on Linux x86-64 with a Hirsel kit, GNU Make, Bash, jq, cc and rustc.

    make check HIRSEL=hirsel
    target/hirsel rf-fused-8
    target/peer rf-fused-8
    target/rust rf-fused-8

The check runs the focused laws and verifies each engine independently against
the row ID, checksum and logical work count in workload.json. It checks
rejection of malformed IDs and wrong argument counts. Kernel durations
must be positive. All compilers target x86-64-v3. Portable wall time and PMU
counters cover the entire process, including warmup and verification.
The kernel_ns field covers the measured loops alone. Counters and nanosecond
samples must be compared separately. Each row emits one JSON object.

| Rows | Timed work and readback |
| --- | --- |
| simple-iter, simple-iter-1col | 10,000 rows, six scalar columns, three or one position updates per row. Verify every position, including untouched columns. |
| simple-insert | Five fresh 10,000-row worlds after a separate warmup world. Each row pushes 25 scalar fields, an identity matrix and three unit-X vectors. Reserve storage before timing. Sum every field of all six worlds. Work counts timed rows. |
| heavy-compute | 1,000 dense matrices, 300 warmup passes then 1,000 timed passes. Each inversion factors 12 minors and one determinant, stages 16 outputs and copies them back. A rotating determinant trace distinguishes skipped pairs. Verify all 33 columns and count inversions. |
| fragmented-iter | 26 separate 20-element columns, 100 warmup passes then 900 timed passes per column. f32 adds one, f64 doubles and halves outside timing to normalize. Work counts updates. |
| add-remove | Two passes per frame over 10,000 rows. Add a generation and consume it before clearing. Count both operations. Unlike Koru's idempotent writes, the generation check detects missing frames. No archetype migration occurs. |
| rf-sweeps, rf-stripe, rf-fused | One shared velocity and eight positions. Update 1, 2, 4 or 8 positions. Sweeps run frames per rule, stripes run rules per frame after an extra initial firing, fused runs one pass per frame. Sweeps and fused use the same one-rule function as a noise control. Work counts position writes. |
| layout-aos, layout-soa | 40,000 six-field f32 particles with nonuniform velocity. Count three position writes per row and verify every result. |
| sparse-mask, sparse-index | A permutation selects 1,000 of 10,000 rows. Compare a masked scan with a prebuilt index. Only sparse-index hoists selection. Work counts active updates. |
| churn | Alternate two sets of 10,000 IDs with dense swap-removal and insertion. Count both operations. Sum every removed payload and verify both directions of the final mapping. |

Unless specified above, 100 warmup frames precede 1,000 timed frames.
Both scalar widths are instantiated from the same C source in width.inc.
The [Rust peer](peer.rs) specializes generic kernels for each width and
pairs each dense position column with its velocity using slice iterators.
It uses checked indexing and dense swap removal elsewhere. Epoch 2 adds
Rust as the third engine while retaining every C and Hirsel row. The C peer
counts operations inside the loops. Hirsel and Rust report logical work
from dimensions and verified results. Neither counter alone proves emitted
loop structure. Inspect disassembly before attributing a speed difference.
