# Primes Drag Race

Pure Hirsel and faithful C17, C++20, and Rust implementations of Dave Plummer's
[Primes Drag Race](https://github.com/PlummersSoftwareLLC/Primes/tree/drag-race)
`algorithm=base,faithful=yes` contract.

Each pass allocates and initializes a fresh dynamic sieve, represents odd
candidates only, searches odd factors from 3 through the square-root bound, and
clears multiples from `factor * factor` by `2 * factor`. Both packed `bits=1`
and byte `bits=8` variants support one or many worker threads. The default
runner prints the standard semicolon output for the five-second mode. `--passes
N --json` is deterministic and includes the exact count, prime sum, and digest.

## Verification

```bash
make test
make verify
make race THREADS=4
```

The laws check the historical counts `4, 25, 168, 1229, 9592, 78498` at
limits `10, 100, 1000, 10000, 100000, 1000000`, and the million-prime sum
`37550402023`.

## Measured tables

Fresh runs on `bazelbox-05` (13th Gen Intel Core i9-13900) used the shared compiler kit, x86-64-v3, P-cores `0,2,8,10`, and exact fixed-pass prime-count, sum, and digest checks. The fixed-pass window uses 32 passes for one thread and 64 passes for four threads.

### Five-second Drag Race

| bits | threads | Hirsel | C17 | C++20 | Rust |
|---:|---:|---:|---:|---:|---:|
| 1 | 1 | 8,445 | 10,789 | 11,891 | 10,061 |
| 8 | 1 | 7,708 | 11,742 | 12,678 | 11,223 |
| 1 | 4 | 22,408 | 38,535 | 34,801 | 33,095 |
| 8 | 4 | 33,588 | 33,802 | 42,657 | 35,061 |

Values are passes completed in 5 seconds. The timed runner verifies the exact `78,498` prime count at completion. Fixed-pass JSON rows additionally report the matching `37,550,402,023` prime sum and digest.

### Fixed-pass perf ratios

Counters were collected with `perf stat` around the acknowledged fixed-pass kernel. Values below are Hirsel divided by the named reference. The full raw counter table and assembly evidence are in `/home/sam/.cache/hirsel-reports/primes-drag-race-20261229/report.md`.

| bits | threads | reference | instructions | cycles | branches | branch-misses | L1-dcache-load-misses |
|---:|---:|---|---:|---:|---:|---:|---:|
| 1 | 1 | C17 | 2.1466 | 1.1841 | 4.0019 | 1.2307 | 1.0104 |
| 1 | 1 | Rust | 1.6694 | 1.1142 | 2.0023 | 1.1385 | 2.6403 |
| 8 | 1 | C17 | 2.2598 | 1.2992 | 4.0019 | 1.3208 | 5.0303 |
| 8 | 1 | Rust | 1.5064 | 1.2781 | 2.0023 | 1.2304 | 4.8474 |
| 1 | 4 | C17 | 2.1471 | 1.1844 | 4.0028 | 1.4683 | 0.6679 |
| 1 | 4 | Rust | 1.6697 | 1.0470 | 2.0027 | 1.3758 | 1.5712 |
| 8 | 4 | C17 | 2.2605 | 1.3292 | 4.0026 | 1.4053 | 4.3329 |
| 8 | 4 | Rust | 1.5068 | 1.3508 | 2.0027 | 1.3499 | 4.3708 |
