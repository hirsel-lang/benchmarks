# Hirsel Sharkbench comparison

## Archived baseline

Measured on an AMD Ryzen 9 5950X with Docker 29.6.2. Sharkbench capped each
benchmark container at one CPU equivalent. The app builds used Docker's
`--no-cache` mode with host page-cache drops disabled. Build time excludes base
image downloads and the `hirsel:local` compiler image build.

Hirsel source revision `d2d6334b7a6e7a26f2984609ee5ab9afa71c7ca0`.

Computation uses 15 measured rounds after one warmup.

### Computation

| Benchmark | Language version | Median time (ms) | Median memory (bytes) | Build (ms) |
| --- | --- | --- | --- | --- |
| hirsel/llvm-0.1 | 0.1 | 1118 | 614400 | 4033 |
| c/gcc-10 | 16 | 1599 | 450560 | 668 |
| rust/rust-1.40 | 1.80 | 1128 | 471040 | 945 |


Web uses five 15-second measured rounds at concurrency 32 after one warmup.

### Web

| Benchmark | Language version | Framework version | Median RPS | P99 RPS | Median latency (µs) | P99 latency (µs) | Median memory (bytes) | P99 memory (bytes) | Errors | Build (ms) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| hirsel/std-http-0.1-llvm-0.1 | 0.1 | 0.1 | 8764 | 8382 | 3419 | 5040 | 6213861 | 8027897 | 0 | 27546 |
| rust/hyper-1-rust-1.98.1 | 1.98.1 | 1 | 18582 | 17663 | 1671 | 2660 | 9125756 | 11471421 | 0 | 19674 |
| rust/axum-0.8.9-rust-1.98.1 | 1.98.1 | 0.8.9 | 13733 | 13375 | 2373 | 3316 | 17154703 | 18916311 | 0 | 17018 |

The first Hirsel web run aborted during warmup after the load tester reported
request errors. The verbose Hirsel run and both Rust peer runs completed every
round with zero errors. See the per-run logs for the measurements. Hyper resolved
to 1.13.0 in the upstream benchmark's Rust 1.98.1 Docker build.

## Post-optimization run

Docker rebuilt `hirsel:local` from `33cc42ee98763f8615eb528f3af3c5fcd5fb3b3c`
in 2m 23.8s with the existing BuildKit caches. Both release apps compiled with
the default Docker seccomp profile and no `HIRSEL_MEMORY_LIMIT` override.
The computation and web validation commands passed. Web validation completed
30,362 requests at concurrency 32 with zero errors and passed the fixture's
request-count check.

The web app shrank from 187 to 114 physical lines. It prepares four shareable
JSON formats at startup. Each request sends a GET through a fixed-origin
endpoint, decodes the full fixture map and uses a typed JSON response.
The endpoint API uses `call` and `fetch_read`. The whole-body `get` and
`fetch_all` APIs take a client and a full URL. The server uses
`std.http.defaults()` with a 512 KiB handler reservation to cover a 256 KiB
decode bound, the upstream body and the request's other allocations.

### Interleaved computation

Each peer kept its one-CPU Docker container across one warmup and 15 measured
rounds. One peer ran at a time, in rotating order. Sharkbench kept its own
cooldown, workload, response checks and statistics.

| Benchmark | Median time (ms) | Median memory (bytes) | Build (ms) |
| --- | ---: | ---: | ---: |
| Hirsel baseline `d2d6334b` | 1118 | 614400 | 4033 |
| Hirsel `33cc42ee` | 1269 | 630784 | 3042 |
| Rust 1.80 | 1144 | 471040 | 893 |
| C, GCC 16 | 1612 | 446464 | 658 |

### Interleaved web at concurrency 32

Each peer kept its server across one warmup and five 15-second measured
rounds. Each server, its fixture and its load generator shared a private
loopback network namespace. The baseline used host loopback. Both setups
keep HTTP traffic on loopback. Sharkbench validated the response bodies and
checked the number of upstream GETs against successful responses after every
round. Every post-optimization warmup and measured round had zero errors.
The checkout has no Go standard-library `net/http` variant.

| Benchmark | Median RPS | RPS low tail¹ | Median latency (µs) | P99 latency (µs) | Median memory (bytes) | P99 memory (bytes) | Build (ms) | Main LOC |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Hirsel baseline `d2d6334b` | 8764 | 8382 | 3419 | 5040 | 6213861 | 8027897 | 27546 | 187 |
| Hirsel `33cc42ee` | 17635 | 16992 | 1784 | 2708 | 6278873 | 8577351 | 23017 | 114 |
| Hyper 1.13.0, Rust 1.98.1 | 20145 | 19548 | 1552 | 2408 | 6430916 | 8937013 | 17322 | 199 |
| Axum 0.8.9, Rust 1.98.1 | 15527 | 15184 | 2101 | 2949 | 13579059 | 16263413 | 17795 | 65 |

¹ Sharkbench records the low tail of per-second throughput in `rps_p99`.

The new Hirsel run measured 2.01× the archived throughput and 47.8% lower
median latency. Median Docker memory rose 1.0%. The web app image built
16.4% faster. The computation median rose 13.5% against its archived run.

### Hirsel CPU profile at concurrency 32

A 12-second `perf record` captured 2,389 cycle samples with zero losses.
The profiled executable matched the timed executable byte for byte. The
figures weight samples by their cycle periods and use the matching detached
DWARF for Hirsel functions. Unresolved and unattributed work is included
under other user space.

| CPU work | Share of sampled cycles |
| --- | ---: |
| Kernel and syscalls | 37.77% |
| JSON decode | 26.77% |
| Allocator and memory charging | 7.81% |
| Runtime scheduling and synchronization | 3.43% |
| Map insertion | 3.35% |
| HTTP and routing in user space | 3.10% |
| JSON encode | 0.59% |
| Other user space | 17.18% |

The largest kernel cost was the TCP send and receive paths at 28.96% of
all sampled cycles. The direct `epoll_wait` path accounted for 1.63%.
The largest individual user-space functions were `json.read_shape`
(12.49%), `json.typed_string` (4.81%), `json.string_run` (3.69%), and
`Heap::allocate_owned` (2.80%).

A separate 12-second `perf stat` window counted 694,773 `epoll_wait`,
586,751 `sendto`, 488,972 `recvfrom`, and zero `sendmsg` calls. The ratio
was 1.18 `epoll_wait` calls per `sendto`. A ratio against `sendmsg` is
undefined for this capture.

The local evidence is under `result/post-33cc42ee/`. It includes both
validation logs, per-peer round logs and fresh CSVs, the Docker CPU quotas,
and `profile/split.txt`, `profile/stat.log` and `profile/perf.data`.
