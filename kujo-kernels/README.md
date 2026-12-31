# Kujo-derived numeric and JSON kernels

This suite adapts the faithful workload shapes from Kujo's `benchmarks/grace-ichor`
at pinned upstream revision `2256c9425e3cb8dd4c67579c118ad78fe603944`.
Kujo is not executed by this suite. The ports use an independent Go peer,
exact answer and work-count checks, and PMU counters through the shared portable
harness.

The faithful rows are `tail-lcg`, `vector-sum`, `json-count`, `mandelbrot`,
`collatz`, and `sort`. `jump-lcg` and `hoisted-vector-sum` are separate source
controls. They perform different observable work and must not be combined with
faithful rankings.

The fixtures preserve Kujo's published shapes and full-size inputs. The JSON
payload is 100,000 objects and 7,827,791 bytes. Numeric rows use 50 million LCG
steps, a one-million-element vector with 500 passes, Mandelbrot at 2000² with
200 iterations, Collatz through one million, and two million sort elements.
The expected answers and work counts are checked in every row, so a timing result
cannot hide a semantic or workload-size mismatch.

Kujo's published v1.12.0 screenshot was a forthcoming release claim. The pinned
source revision and the source-level `jump` and `hoisted` controls are recorded
here so later measurements remain reproducible.
