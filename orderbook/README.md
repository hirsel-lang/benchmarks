# L2 limit order book

Run `make bench` on Linux with Hirsel, GNU Make, taskset, GNU time, g++ and OpenSSL development headers. Set `HIRSEL` to the compiler path if needed. CPU 25 is the default. `make check` replays the full stream without timing and compares both answers byte for byte with [the receipt](expected.txt). Every measured replay must still match. Run `hirsel test . --all` for the focused FIFO, modification, cancellation, limit and partial-fill law.

## What runs

One instrument, 65,536 reusable order IDs, 64 bid ticks and 64 ask ticks. Each side is ordered outwards from its best possible quote, with a one-tick central spread. Two occupancy masks locate the best live tick. Intrusive FIFO links, level quantities and ID-indexed orders are preallocated. Increases and price changes rejoin at the back. A size reduction at the same price keeps priority. Aggressive orders take the best opposing price first and cancel any quantity left at their limit.

Both implementations start empty. A 64-bit wrapping LCG seeded at 4141 supplies one word per event, mixed by XOR with its right shift by 27. One in eight words requests an aggressive sweep for 1–256 units. Other words choose an ID. An absent ID creates a 1–128 unit order at the nearer of two uniform ticks. A live ID receives a cancel or modification. This is a deterministic synthetic churn workload with fixed price bands. There is no network, arrival queue, historical feed or per-event heap allocation in the matching loop.

**Exact parity** across 10,000,000 events yielded 3,306,148 trades and 143,499,357 units of volume. Final SHA-256 was `5b4e98d38be4fbbba7e89655f11284b0ffd67b4bf55ac7c115ee83456f50ccf1`. The hash covers 128 levels in index order, each encoded as index and depth, FIFO pairs of ID and remaining quantity, then a zero ID. Every field is an unsigned little-endian 64-bit word. Hirsel also checks links, occupancy, depth and live count before returning its digest.

## CPU 25 results

Intel Core i9-13900, Linux 7.0.0-22-generic, glibc 2.43. Hirsel e53f109959f56bf63b107b903ac2c7a58beebdcf release and g++ 15.2.0 `-O3 -march=native`. Shared machine, single efficiency core. Three runs each, interleaved C++ / Hirsel / Hirsel / C++ / C++ / Hirsel. Medians by column and maximum process RSS per mode. [Raw runs](results.txt) include variation across samples.

Measured Hirsel executable SHA-256 was `727ea24f2728d573b6d9ebf5af5470d9e6aa40e63ffc40f706f4cbbffa7c887a`.

| Engine | Stream ms | M events/s | Peak MiB | Sampled M events/s | Sampled peak MiB | p50 ns | p99 ns | p99.9 ns | p99.99 ns |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Hirsel | 281.47 | 35.53 | 4.33 | 15.55 | 80.60 | 39 | 109 | 159 | 215 |
| C++ | 208.96 | 47.86 | 10.64 | 16.62 | 87.07 | 36 | 93 | 138 | 187 |

Stream time covers word generation and processing. Sampled time adds two monotonic clock reads per order and the sample write. Per-order latency covers the engine call between the reads. Percentiles use nearest ranks in all ten million observations. Hashing and sorting occur after timing. GNU time measures whole-process high-water RSS including hashing, library overhead and the 76.29 MiB sample array when touched.

Clock-only p50 / p99.99 was 18 / 23 ns for Hirsel and 18 / 22 ns for C++. The raw percentiles include that cost. Instrumentation more than doubles wall time for both engines. Hirsel's p99.99 ranged from 185 to 234 ns and C++ from 176 to 234 ns. These overlapping ranges limit conclusions about the 28 ns median gap.

A [separate diagnostic](tail.txt) replays the stream after sampling to group events at or above that run's p99.99, including ties. Sweeps with at least two fills account for 8.82% of input and 248 of 1,009 slow Hirsel events (24.6%), versus 328 of 1,016 for C++ (32.3%). Adds account for 453 slow Hirsel events out of 4,422,885 adds. The same run processed 2,165,130 cancels, 2,162,467 modifications and 1,249,518 sweeps. These are service-time samples. They cannot isolate scheduler pauses or attribute stalls to an allocator.

Reproduction writes `target/results.txt` and `target/tail.txt`. The diagnostic's additional sort and replay storage are excluded from both reported RSS modes.
