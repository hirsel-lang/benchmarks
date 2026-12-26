# Allocator stress across cores

Run `make bench` on Linux with Hirsel, GNU Make, taskset, GNU time, GCC and Cargo. Set `HIRSEL` to the compiler path if needed. The default `FIRST_CPU=16` uses CPUs 16 through 16+T−1. Choose 16 consecutive physical cores of the same type. Run `hirsel test . --all` for the batch contents law.

`make check` executes every case at 1, 4, 8 and 16 workers with timing disabled. C, Rust and Hirsel must print identical checksums for all 16 cases before `make bench` starts measuring. Each timed result must match again. The checksum sums length × 65536 + first byte × 256 + last byte over all released blocks, plus the final dependent index for each scratch block. It is independent of worker completion order.

## Workloads

These are fixed-work ports of four [mimalloc-bench workloads](https://github.com/daanx/mimalloc-bench/tree/79054440fe3de71e812dd53fbdae2d294cc96c67/bench). The results compare the three implementations here. The upstream drivers have different stopping rules, distributions and synchronization. All peers fill the requested payload and stamp its last byte using the same wrapping 64-bit generator. C uses a compiler memory barrier and Rust uses black_box to keep writes observable.

- **alloc-test** toggles random slots in a half-populated table of 10,000. A two-band 80/20 distribution concentrates access on 2,000 slots. The nine size bands span 8–4,095 bytes. Setup fills 8–999 byte blocks.
- **larson** preloads 5,000 blocks per long-lived worker and replaces random victims with 8–999 byte allocations, freeing before allocating. Each worker keeps its own table for the run.
- **xmalloc** transfers batches of 64 separate 64-byte allocations over four-deep queues. Each pair splits producer and consumer roles. Hirsel moves the last Shared holder through a connection, C uses a pthread mutex and conditions, and Rust uses sync_channel. The consumer reads and releases each batch. At 1T the worker consumes its own batches, so 1→16 includes the cost of switching to cross-thread transfer.
- **cache-scratch** releases a parent-allocated block and then allocates 16,384 small 16-byte blocks per worker, one at a time. Each gets 4,096 dependent byte updates so the compiler cannot fold the loop into a final constant store.

Count one slot update, transferred block or scratch block as one operation. Work scales with T at 1,048,576 operations per worker (16,384 for scratch). Throughput includes setup, worker creation, joins and cleanup of worker data. Hirsel uses Tasks and Cores with one dedicated unit per worker. T counts workload workers, independent of runtime support threads. The same taskset mask constrains all threads in each process. GNU time reports whole-process high-water RSS.

## Measurements

Intel Core i9-13900, Linux 7.0.0-22-generic, glibc 2.43, CPUs 16–31 (16 physical efficiency cores). Hirsel e53f109959f56bf63b107b903ac2c7a58beebdcf release, GCC 15.2.0 `-O3 -march=native -pthread`, Rust 1.99.0 `cargo build --locked --release` with the system allocator. Each row uses the median of three interleaved process runs per peer, rotating the starting implementation. MiB is the maximum peak across those runs. [Raw runs](results.txt) include checksums, elapsed nanoseconds, peak KiB and M operations/s. Reproduction writes `target/results.txt`.

Measured Hirsel executable SHA-256 was `ec03674a84da7272cffae9fb68bc7187640abfc9dca94d01f179b776bd670d94`.

| Workload | Peer | 1T Mops/s | 4T | 8T | 16T | 16T / 1T | Wall ms 1 / 4 / 8 / 16 | Peak MiB 1 / 4 / 8 / 16 |
|---|---|---:|---:|---:|---:|---:|---|---|
| alloc-test | Hirsel | 6.713 | 24.960 | 42.262 | 63.352 | 9.44× | 156.19 / 168.04 / 198.49 / 264.82 | 11.50 / 36.00 / 68.96 / 133.68 |
| alloc-test | C | 20.520 | 65.198 | 118.003 | 183.380 | 8.94× | 51.10 / 64.33 / 71.09 / 91.49 | 6.36 / 20.11 / 38.36 / 74.86 |
| alloc-test | Rust | 19.389 | 58.585 | 108.730 | 168.074 | 8.67× | 54.08 / 71.59 / 77.15 / 99.82 | 6.92 / 21.11 / 39.61 / 76.61 |
| larson | Hirsel | 5.506 | 15.852 | 27.069 | 37.282 | 6.77× | 190.45 / 264.58 / 309.89 / 450.01 | 7.69 / 21.69 / 40.39 / 77.65 |
| larson | C | 32.775 | 53.618 | 94.346 | 148.771 | 4.54× | 31.99 / 78.23 / 88.91 / 112.77 | 4.61 / 13.61 / 25.61 / 49.61 |
| larson | Rust | 28.384 | 51.908 | 97.578 | 143.379 | 5.05× | 36.94 / 80.80 / 85.97 / 117.01 | 5.18 / 14.11 / 26.11 / 50.36 |
| xmalloc | Hirsel | 15.134 | 15.991 | 22.747 | 38.951 | 2.57× | 69.29 / 262.29 / 368.77 / 430.73 | 2.75 / 2.92 / 2.77 / 3.02 |
| xmalloc | C | 30.697 | 10.718 | 11.517 | 24.604 | 0.80× | 34.16 / 391.32 / 728.35 / 681.90 | 1.90 / 1.90 / 1.61 / 1.61 |
| xmalloc | Rust | 23.816 | 8.963 | 11.479 | 20.944 | 0.88× | 44.03 / 467.98 / 730.79 / 801.06 | 2.38 / 2.41 / 2.17 / 2.15 |
| cache-scratch | Hirsel | 0.099 | 0.386 | 0.736 | 1.426 | 14.40× | 165.49 / 169.90 / 178.10 / 183.82 | 2.88 / 2.59 / 2.83 / 3.02 |
| cache-scratch | C | 0.128 | 0.509 | 0.949 | 1.963 | 15.32× | 127.89 / 128.72 / 138.06 / 133.55 | 1.90 / 1.61 / 1.61 / 1.90 |
| cache-scratch | Rust | 0.129 | 0.515 | 0.808 | 1.325 | 10.23× | 126.56 / 127.20 / 162.25 / 197.86 | 2.42 / 2.16 / 2.17 / 2.16 |

## Where the time went

[Separate 8T profiles](profile.txt) use CPUs 16–23, `perf record -F 2003 -e cpu_atom/cycles/u` and `perf report --stdio --no-children`. The counters below come from separate perf stat runs. Sampling indicates hot paths and does not measure time blocked.

- At 16T Hirsel used 1.79× C's peak RSS on alloc-test and 1.57× on larson. Live payloads match. Metadata, size classes and retained pages all contribute to process RSS, so the gap cannot be assigned solely to fragmentation. In the 8T profiles, alloc_wide and return_slot together took 22.53% of alloc-test samples and 17.97% of larson. Slot lookup and payload readback also appear near offsets 0x1b1f77 and 0x1b40df.
- Cross-thread release has the weakest Hirsel scaling. In xmalloc, lock and unlock together took 26.69%, small allocation 16.61%, return_slot 11.04%, settle 9.61% and free_miss 6.16%. There were 63,226 context switches versus 819 in larson. C and Rust incurred 176,751 and 201,496 switches respectively on xmalloc. Hirsel still led at 16T. The queues and release mechanisms differ, so this measures the complete handoff path. There is no evidence here of a single global lock serializing all workers.
- Scratch spends most sampled cycles in the dependent byte loop at 0x1b2640–0x1b2661. This row primarily measures access locality. The shared host showed run-to-run variation, particularly in Rust scratch at 16T (134.5–220.0 ms). Small differences there are inconclusive.
