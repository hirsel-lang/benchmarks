# Exact kernels

Nine kernels written operation for operation in Hirsel, C and Rust. Every arm rounds the same
way, so a row fails unless all three print the same bits. A difference in time is then a
difference in generated code.

| Row | What it stresses |
| --- | --- |
| `nbody` | Thirty coordinates live in locals, more than there are vector registers |
| `nbody-simd` | The same on four-lane packets |
| `mandelbrot`, `mandelbrot-simd` | A short float loop with an early exit |
| `spectral-norm`, `spectral-norm-simd` | Division, and integers converted to floats |
| `fannkuch` | Bounds checks and small array loops |
| `row4`, `row8` | The carry-chained row update of a line diff, four or eight words to a row |

`nbody` uses a correctly rounded square root. The fastest published programs start from
`rsqrtss` and refine it, which gives different bits and is not comparable.

The scalar peers are built for x86-64-v2 and the packet peers for x86-64-v3, the levels at
which Hirsel builds scalar and vector functions. Contraction is off everywhere.

Run one kernel by hand as `KERNEL SIZE REPS`. It prints the median nanoseconds of one
repetition over 15 trials. Packet sizes must be a multiple of eight.
