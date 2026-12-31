# Kujo-derived numeric and JSON kernels

This suite adapts the faithful workload shapes from Kujo's `benchmarks/grace-ichor`
at pinned upstream revision `2256c9425e3cb8dd4c67579c118ad78fe603944`.
Kujo is not executed by this suite. The ports use independent C and Rust peers,
exact answer/work-count checks, and PMU counters through the shared portable
harness.

The faithful rows are `tail-lcg`, `vector-sum`, `json-count`, `mandelbrot`,
`collatz`, and `sort`. `jump-lcg` and `hoisted-vector-sum` are separate source
controls. They perform different observable work and must not be combined with
faithful rankings.

Kujo's published v1.12.0 screenshot was a forthcoming release claim. The pinned
source revision and the source-level `jump` and `hoisted` controls are recorded
here so later measurements remain reproducible.
