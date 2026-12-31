# Osprey compute kernels for Hirsel

These 22 single-threaded workloads follow Osprey at `79989f2` as preserved in Koru's reference corpus at `67a2c9c`. The integers in [oracles.txt](oracles.txt) come from that snapshot's per-case expected.txt files. Each program prints one decimal integer and a newline.

Run from the benchmarks repository with Hirsel and GCC on PATH.

```sh
make -C osprey-compute-kernels check
osprey-compute-kernels/target/hirsel binarytrees
osprey-compute-kernels/target/c/binarytrees
```

The check compares each release binary's complete stdout with its oracle. The portable [workload](workload.json) also pins the SHA-256 of those exact bytes. It collects whole-process wall time, user-mode instructions and cycles, and peak RSS. For a single row in an unpacked Hirsel performance bundle, run `bash hirsel-perf/run --workload "$PWD/osprey-compute-kernels" --rows osprey-compute-kernels/wordfreq`.

## Comparison details

* The four generated inputs use Osprey's deterministic seed 1. Both programs compute the two MINSTD steps per index. Neither reads random data.
* The 17 scalar kernels keep the recursive and iterative algorithms. Most nonnegative Hirsel arithmetic uses checked u64. The GCC peers use int64_t.
* Each binarytrees run builds, traverses and frees 1,200 depth-13 trees with one heap allocation per node. The checksum alone cannot prove allocation counts. Measure allocation behavior separately before drawing conclusions.
* Both exprtree implementations materialize the recursive tree before evaluating it. The C port adds teardown after each evaluation so both pay that cost.
* Wordfreq uses Hirsel's string-keyed Map and the Koru snapshot's wordfreq.map.c chained hash table, with teardown added. Textstats runs the string operations on the actual words. Listops uses a contiguous Hirsel List and a C stack array. These measure different storage costs from Osprey's persistent list.
* The parallel, hoisted and arena transformations are outside this faithful serial comparison. The `wordfreq-fold` row is a separate `fold` control with an independent C peer. Its algebraic reduction preserves the weighted checksum while removing the temporary map, so it must not be merged into the faithful ranking. Primes counts by trial division. The dedicated [sieve suite](../primes-drag-race/) covers the other algorithm.

See [LICENSE.osprey](LICENSE.osprey) and [LICENSE.koru](LICENSE.koru) for the MIT notices covering the reference programs and adaptations.
