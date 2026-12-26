# RESP3 in-memory store

Install Redis Server and the hiredis headers and library. Run `make check` or `make bench` as in the [shared method](METHOD.md). The measured peer was Redis 8.0.5 with persistence disabled, using hiredis 1.2.0 for HELLO negotiation. Both servers listen on port 32756 in turn.

The [server](main.hirsel) hands each receive buffer to one task owning a shared map. That task consumes complete commands in order, preserves incomplete input, and returns the replies together. It accepts bulk-string argument arrays up to 64 KiB and 256 elements. The workload covers a subset of Redis. HELLO 3 advertises server and protocol. The driver requires a RESP3 map with protocol 3, then checks exact reply bytes.

The [client](load.c) writes one byte at a time, reads another connection's binary value, checks mixed hit and miss arrays and an INCR error, then varies binary lengths from empty through 16 KiB. Sixteen connections each issue 8,192 operations cycling through PING, SET, GET, MGET and INCR. Each has a separate value key and counter. MGET reads that key and a missing key. The timer spans a whole batch through the final verified reply. Throughput counts individual operations.

| Server | Pipeline | Ops/s | Batch p50 µs | Batch p99 µs | Peak KiB |
|---|---:|---:|---:|---:|---:|
| Hirsel | 1 | 128336 / 176619 | 124.66 / 80.45 | 147.87 / 136.34 | 3508 / 3488 |
| Redis | 1 | 207525 / 245858 | 67.77 / 57.02 | 159.04 / 122.77 | 14948 / 14948 |
| Hirsel | 16 | 2667712 / 2501558 | 94.71 / 101.36 | 116.55 / 120.57 | 3564 / 3488 |
| Redis | 16 | 2275537 / 2389975 | 101.74 / 99.97 | 173.11 / 143.68 | 14996 / 15128 |

[Receipts](results.txt) show 131,072 correct commands per timed row. Hirsel saturated its CPU at both depths. Batching amortizes the socket operations and the two channel transfers per buffer. The single-command shortfall warrants profiling the handoff and wakeup path.

The separate [CPU profile](profile.txt) puts park_word at 4.21%, run_one and live bounded receive at 3.82% each, and I/O wait at 3.06%. Both pipeline depths share the profile, so it cannot apportion the P=1 gap by itself.
