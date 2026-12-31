# Iteration and bounded channels

Hirsel and Rust run the [iteration models and channels](https://github.com/korulang/koru-benchmarks/tree/67a2c9cd196c0033ef9c668aa6db018753dabb94/suites) from Koru's MIT-licensed benchmark corpus. [LICENSE.koru](LICENSE.koru) records the source license. The pinned oracles in [workload.json](workload.json) apply independently to both implementations.

Run the portable runner with `--workload /absolute/path/to/iteration-koru`. The two release executables use x86-64-v3. Each accepts `ROW COUNT`, for example `fms-hash-opaque 10000000`. Run `hirsel test . --frozen --exact local/iteration_koru@1/main/iteration_and_channel_oracles` for arithmetic, empty, odd-tail, queue saturation and per-producer ordering checks.

| Tier | Work |
| --- | --- |
| literal and opaque | The same operations take a compile-time bound or a parsed argument. Filter evens or use the modular predicate over 1 through 10,000,000 and sum triples. The producer case passes each even value to a callback. Tail search visits 9,999,999 candidates starting at zero. |
| array | Scan ten million materialized 64-bit values. The internal timer starts after the array is filled. |
| pump | A single producer offers up to 128 items per pass to a 1,024-slot FIFO, then four receive turns take one apiece. Both scalar and owned record variants check each ID, including each of 249,736 rejected offers, and verify closure after drain. The record models ownership transfer without claiming Koru's static disposal guarantee. |
| callback | Directly deliver one million integers to a function. Zero queued packets. |
| fan-in | Four Hirsel tasks or four Rust OS threads send interleaved sequences to one consumer on a single pinned CPU. Per-sender FIFO checks, joins, a million packets and their sum establish delivery. This is a Hirsel extension to the single-thread pump. |

Wall time, instructions and cycles cover each entire process. Kernel nanoseconds exclude process startup, argument parsing, array construction and output. Literal, early-exit and callback results may fold. Visit counts describe logical work. Inspect counters and emitted code before inferring physical iterations. Each tier stands alone.
