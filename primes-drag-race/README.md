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

The current portable fixed-pass receipt is maintained in the Hirsel report at
`/home/sam/.cache/hirsel-reports/primes-drag-race-20261229/report.md`.
Measurements use the shared compiler kit, x86-64-v3, fresh 1,000,000-element
sieves, and exact count parity on every row.

| Mode | Hirsel passes | C passes | Rust passes | Check |
|---|---:|---:|---:|---|
| bits=1, 1 thread, fixed | 32 | 32 | 32 | 78,498 primes |
| bits=8, 1 thread, fixed | 32 | 32 | 32 | 78,498 primes |
| bits=1, 4 threads, fixed | 64 | 64 | 64 | 78,498 primes |
| bits=8, 4 threads, fixed | 64 | 64 | 64 | 78,498 primes |
