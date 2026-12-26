# GAP Benchmark Suite

Five pure Hirsel graph kernels run against [GAPBS at 941462c](https://github.com/sbeamer/gapbs/tree/941462c7c42e786e4e006a9211b0576ef78d23f7).
The [upstream directory](upstream/) contains the original kernel and support
sources and their [license](upstream/LICENSE). [peer.cc](peer.cc) calls the C++
kernels directly and records full results.

## Reproduce

Use the Hirsel kit, GNU Make, Bash, GCC with OpenMP, coreutils and taskset
on Linux x86-64. Both builds and all inputs work offline.

```sh
hirsel test . --all --offline
make check
make measure CPU=25 PAIR=25,26 SCALE=13 ROUNDS=5
```

Hirsel implements GAPBS's R-MAT generator, including the MT19937 streams seeded
from 27491095, 2¹⁸-edge blocks, libstdc++ paired shuffle and weights 1 through
255. Supported scales are 4 through 15 with 16 draws per nominal vertex.
Each graph is symmetrized, loops dropped and parallel arcs reduced to their
minimum weight. Like GAPBS, the vertex count is one past the largest sampled
ID. At scale 13 that gives **8,191 vertices and 102,124 undirected edges**.
The source is the first non-isolated vertex, 0 in this run.

The two generators independently produce the same sorted weighted graph.
The first little-endian u64 is the vertex count, followed by one u64 per arc
with source at bit 24, destination at bit 8 and weight in the low byte.
`cmp` checks the complete files before the kernel comparisons. Hirsel loads
CSR offsets, 32-bit destinations and byte weights. GAPBS uses its own
`Builder` and `WeightedBuilder` from the same deterministic stream.

## Exact results

Round zero compares all cases and both worker counts before recording times.
Every subsequent pair must match both each other and the round-zero bytes.
See the [graph and per-output SHA-256 receipts](results/parity.txt).

| Kernel | Hirsel | GAPBS | Matched result |
|---|---|---|---|
| BFS | Direction-switching frontier | DOBFS | Depth sum 16,634 |
| PageRank | Synchronous pull | PageRankPull from pr_spmv | L1 0.8181907643793238 |
| Connected components | Iterative traversal | Afforest | 1,756 components, hash 12038892192966516041 |
| SSSP | Dial's 256 circular buckets | DeltaStep, δ = 4 | Distance sum 364,316 |
| Triangles | Ordered row intersections | OrderedCount | 1,180,925 |

BFS compares depths derived from the two parent trees, allowing different
valid parents at the same depth. BFS and SSSP encode unreachable vertices
as 1,073,741,823 and exclude them from sums. Components compare every minimum-ID
label. The rolling hash starts at zero and multiplies by 1,000,003 before
adding each label modulo 2⁶⁴. PageRank uses 20 synchronous iterations, damping
0.85 and GAPBS's treatment of dangling vertices. Every FP32 score matches
bitwise. The L1 summary is the FP64 sum of absolute scores in vertex order.
The other vectors contain 32-bit integers. Triangle counts are 64-bit integers.

## Measurements

Median elapsed milliseconds for five interleaved Hirsel/C++ pairs per case on
an Intel Core i9-13900, Linux 7.0.0-22-generic. Hirsel `e53f109959` used
`--release`. GCC 15.2.0 used `-O3 -march=native -ffp-contract=off -fopenmp`.
[Raw samples](results/graph.tsv) are nanoseconds.

| Kernel | Hirsel 1 | C++ 1 | Hirsel 2 | C++ 2 |
|---|---:|---:|---:|---:|
| BFS | 0.175 | 0.148 | 0.409 | 0.206 |
| PageRank | 5.356 | 3.785 | 5.650 | 4.150 |
| Connected components | 0.461 | 0.289 | 0.752 | 0.334 |
| SSSP | 1.090 | 0.902 | 1.532 | 0.877 |
| Triangles | 42.713 | 34.975 | 43.923 | 36.934 |

One worker runs on CPU 25. Two workers run two concurrent independent queries
on CPUs 25 and 26 with a shared immutable graph, using Hirsel units or C++
threads and one OpenMP thread per query. The two-worker interval runs from
the first query start to the last finish. It measures batch throughput.
Thread creation, graph generation, loading, hashing, output and verification
are outside the timer. Kernel allocations are included. Small queries are
especially sensitive to wakeup and scheduling skew.

## Performance findings

Triangle counting dominates elapsed time. In a separate 45-sample
`perf record -e cycles:u` run, the hot intersection loop at 0x1b39ac–0x1b39c1
checks a destination index, loads the neighbor and compares the same pair
twice for less-than and equality. The loop also maintains a runtime budget
counter. Compiler improvements could reuse condition flags and prove the
inner cursor bound using the sorted symmetric rows. These observations do
not establish how much time each instruction costs. The other kernels also
differ algorithmically, so their timings alone cannot isolate compiler costs.
