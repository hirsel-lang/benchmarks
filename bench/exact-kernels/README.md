# Exact kernels

Ten kernels written operation for operation in Hirsel, C and Rust. Every arm rounds the same
way, so a row fails unless all engines print the same bits. A difference in time is then a
difference in generated code.

| Row | What it stresses |
| --- | --- |
| `nbody` | Thirty coordinates live in locals, more than there are vector registers |
| `nbody-simd` | Four identical systems, observing only lane 3 so unused lanes can be eliminated |
| `nbody-simd-all` | Four independent systems with all four results checked |
| `mandelbrot`, `mandelbrot-simd` | A short float loop with an early exit |
| `spectral-norm`, `spectral-norm-simd` | Division, and integers converted to floats |
| `fannkuch` | Bounds checks and small array loops |
| `row4`, `row8` | The carry-chained row update of a line diff, four or eight words to a row |

`nbody` uses a correctly rounded square root. The fastest published programs start from
`rsqrtss` and refine it, which gives different bits and is not comparable.

Use `nbody-simd-all` to compare packet throughput. Lane `i` adds `i / 256` to the initial x
coordinate of the second body. Lane 0 reproduces the scalar row. Each system runs 50,000
steps with all ten body pairs, for 200,000 system steps and 2,000,000 pair interactions per
repetition. Each of `lane0` through `lane3` folds all 30 final coordinates and velocities in
the scalar order. The same fold over those four digests in lane order gives `answer`. The
manifest checks all five values against an independent scalar calculation and across peers.

The `hirsel` engine uses the default release target. Packet rows also run `hirsel-v3`
with `--target-cpu x86-64-v3`, matching the ISA available to the GCC and Rust packet
builds. Their scalar builds target x86-64-v2. Contraction is off everywhere.

Run one kernel by hand as `KERNEL SIZE REPS`. It prints the median nanoseconds of one
repetition over 15 trials. Packet sizes must be a multiple of eight.
