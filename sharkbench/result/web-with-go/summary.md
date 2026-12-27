# Interleaved web benchmark with Go peers

Hirsel revision `31741f6cdd1897cdd68b0d35666de4354880b6cf`. The `sharkbench-read-shape` work landed as
`31741f6cdd1897cdd68b0d35666de4354880b6cf Scan typed JSON unsigned values in one pass`,
so `hirsel:local` was rebuilt from the then-current `origin/main`. `hirsel:local` image `sha256:701c619a0b031eecbc275d0bfc02214182e382ecc5dc50e5782e2b8cdfd5f0f3`.

Methodology matched `result/post-33cc42ee`: one peer active at a time in rotating order;
one warmup plus five measured 15-second rounds; concurrency 32; every benchmark container
limited to one CPU equivalent (`NanoCpus=1000000000`); server, fixture and load generator
sharing a private loopback network namespace; response bodies validated and upstream GET
counts checked after every round; Docker `--no-cache` application builds excluding base-image pulls;
host page-cache drops disabled with `SHARKBENCH_KEEP_PAGE_CACHE=1`.

Sharkbench validation completed one zero-error round for all six peers. Every warmup and measured round completed with zero errors.
Independent recomputation of the medians from the per-round logs matched the merged CSV for every peer (`verification.txt`).

## Results

| Benchmark | Median RPS | p50 / p99 Latency | Median RAM | Build | Main LOC |
| --- | ---: | ---: | ---: | ---: | ---: |
| hirsel/std-http-0.1-llvm-0.1 | 13415 | 2222 / 3723 µs | 6467616 B | 22214 ms | 114 |
| rust/hyper-1-rust-1.98.1 | 16836 | 1801 / 3501 µs | 8891924 B | 18144 ms | 199 |
| rust/axum-0.8.9-rust-1.98.1 | 12229 | 2451 / 4191 µs | 6824132 B | 21091 ms | 65 |
| go/fasthttp-1-go-1.20 | 3224 | 812 / 92654 µs | 19901972 B | 21483 ms | 90 |
| go/echo-4-go-1.20 | 2637 | 1117 / 93372 µs | 21044920 B | 27954 ms | 105 |
| go/gin-1-go-1.20 | 2006 | 1430 / 95091 µs | 24253562 B | 28177 ms | 77 |

## Resolved versions

- Hirsel: revision `31741f6cdd1897cdd68b0d35666de4354880b6cf`, std.http framework row `0.1`, LLVM backend row `0.1`.
- Rust: `rustc 1.98.1 (48a229cea 2026-09-01)` for both Rust peers. Hyper resolved to `1.13.0` with `hyper-util 0.1.21` and `tokio 1.54.1`; Axum resolved to `0.8.9` with `reqwest 0.11.27` and `tokio 1.54.1`.
- Go: `go version go1.24.13 linux/amd64` in the `golang:1.24` image for all three Go peers. The directories are named `go-1.20`, but `--only-latest` migrates their Dockerfiles from Go 1.20 to Go 1.24.
- fasthttp peer: `fasthttp v1.54.0` plus `goccy/go-json v0.10.3`.
- Echo peer: `echo/v4 v4.13.3`, `fasthttp v1.54.0` as the upstream client, and `goccy/go-json v0.10.3`.
- Gin peer: `gin v1.10.0`, `fasthttp v1.54.0` as the upstream client, and Go `encoding/json` for JSON.

## Per-round error verification

- `hirsel/std-http-0.1-llvm-0.1`: warmup errors 0; measured-round errors [0,0,0,0,0]
- `rust/hyper-1-rust-1.98.1`: warmup errors 0; measured-round errors [0,0,0,0,0]
- `rust/axum-0.8.9-rust-1.98.1`: warmup errors 0; measured-round errors [0,0,0,0,0]
- `go/fasthttp-1-go-1.20`: warmup errors 0; measured-round errors [0,0,0,0,0]
- `go/echo-4-go-1.20`: warmup errors 0; measured-round errors [0,0,0,0,0]
- `go/gin-1-go-1.20`: warmup errors 0; measured-round errors [0,0,0,0,0]

## Fairness notes

- No Go standard-library `net/http` variant exists in this checkout; only fasthttp, Echo and Gin are present.
- The fasthttp peer uses fasthttp on both the server and upstream-client sides. Echo and Gin are net/http-style server frameworks but still use a shared fasthttp client for the upstream fixture call. All three Go rows therefore couple the server framework to the same upstream-client behavior.
- The Go 1.24.13 runtime kept `GOMAXPROCS=24` inside a `--cpus=1` container (`go-gomaxprocs.txt`); it does not derive runtime parallelism from Docker's one-CPU bandwidth quota. A cgroup snapshot (`cpu-throttling.txt`) showed the Go containers throttled in 85-90% of CPU periods, versus small single-digit percentages for Hirsel and Rust. This matches the roughly 90 ms p99 tails in all three Go runs despite sub-2 ms median latencies.
- Echo uses goccy/go-json through its custom serializer; Gin uses the standard `encoding/json` package despite goccy/go-json being present in `go.mod`.
- Hyper is a lower-level manual implementation (199 physical lines) than Axum (65). The Hirsel app is 114 physical lines; fasthttp/Echo/Gin are 90/105/77.
- Rust dependency resolution is not locked in these benchmark directories; the exact resolved versions above are read from the validation build logs. Go direct dependencies are pinned in `go.mod`, but there is no checked-in `go.sum`.
- The host was shared with unrelated CPU-heavy work during the run (see `host-load.log`). The rotating interleaving keeps that noise symmetric across peers, but absolute results should not be treated as idle-machine numbers.

Artifacts: per-peer build/run logs and CSVs are in `web-*/`, merged CSV in `web_result.csv`, per-round measurements in `rounds.csv`, validation logs in `validate-*.log`, CPU quota proofs in `web-*/cpu-quota.txt`, and the interleaving transcript in `interleave-web.log`.
