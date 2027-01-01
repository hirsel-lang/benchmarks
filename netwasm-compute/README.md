# NetWasm compute kernels

Three allocation-free compute shapes from NetWasm's pinned runtime-performance suite are ported to Hirsel with C17 and safe Rust peers. This port does not execute Koru or NetWasm.

The pinned NetWasm source is `zion-sati/NetWasm` commit `af2bee0300942b9849dc2a774f3b0d801032f07f`. Koru's mirrored benchmark revision is `67a2c9cd196c0033ef9c668aa6db018753dabb94`.

Rows use the published fixed parameters. CRC32 runs over a 1 MiB xorshift32 buffer for 16 chained table-driven passes. Sort runs median-of-three quicksort with a short insertion tail over 100,000 values for 10 rounds. NBody runs the five-body simulation for 1,000,000 steps. Checksums are exact and work counts are pinned. The NBody checksum is the binary64 energy bit pattern.

`make check HIRSEL=...` needs GCC, rustc and jq. It builds all three implementations for the same target CPU (x86-64-v3 by default), runs the Hirsel laws and checks the exact checksum, work count, liveness and malformed arguments for each executable. The Rust peer uses the standard library and compiles directly with rustc. Its CRC and sort inputs and buffers are allocated before timing.

`kernel_ns` covers only the timed loop. Whole-process PMU and wall metrics include process startup and verification and must remain separate from the kernel value.

The upstream NetWasm harness is not vendored. Its Community License 1.0 applies to that harness. These workloads are source-level reimplementations of public compute specifications.
