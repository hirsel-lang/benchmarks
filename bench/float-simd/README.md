# Float packet probes

The portable `simd` workload uses four-column f64 GEMM, one split-complex
radix-2 stage, f32 dot and negative squared L2. It needs Clang, rustc and
an x86-64-v3 host. All rows pin each process to the same CPU.

| Row | Hirsel | Clang | Rust |
| --- | --- | --- | --- |
| `kernels` | Historical scalar source, default CPU | Explicit vectors, v3 | |
| `scalar-v3` | Scalar source, v3 | Scalar source, v3 | Scalar source, v3 |
| `packet-v3` | Explicit vectors, v3 | Explicit vectors, v3 | |

The historical row mixes CPU targets and source styles. Use the other two
rows for matched comparisons. Scalar source allows automatic vectorization.
The packet build replaces only `scalar/kernels.hirsel` with `packet.hirsel`
and runs the same driver. Both C builds use `peer.c` with a separately
compiled `kernels.c` and contraction disabled. The Rust peer uses safe
slices, a non-inlined call and an opaque input after each store.

Each process warms up once, then reports median nanoseconds per call over
31 trials. Each trial runs 128 GEMMs of order 32, 512 FFT stages of
512 butterflies each, and 16,384 calls each to dot and L2 on 385 elements.
Each call follows a store to its input. Every trial checks all GEMM and
FFT words and both final scores. The `perf` counters include warmup,
checks and process overhead.

GEMM visits k in order. The scores accumulate eight independent residues
using separate multiplies and adds, sum by adjacent pairs in lane order,
then visit the scalar tail. L2 negates the final sum. `simd.sum` implements
this pair tree in the packet build.

`bounds` uses u32×8 packets to inspect the release loop after proving both
source and destination extents. The 257-element slice begins at offset one.

`fma` takes the argument count as runtime input to prevent constant folding.
Run the executable with no arguments. Its `closed` entry takes no grants.
`entry` compares rounding and gradual underflow before and after a timed wait.

## Pinned backend code generation

Use the checkout's pinned Clang. Compile `llvm_packet.c` once for each
`-DWIDTH=32 -DLANES=4`, 32/8, 64/2 and 64/4, with `-O3 -ffp-contract=off -fPIC`.
Select `-march=x86-64-v2`, `-march=x86-64-v3` or the AArch64 target. Use
`-S -emit-llvm` to inspect the rounding nodes. Link an ISA's four objects into
one shared library. Link them with `end_of_view.c` as a separate executable to
exercise the last accessible packet before a protected page.

Build `//:hirsel-cranelift-example-float_packet`. Invoke it as
`float_packet TRIPLE OP WIDTH OUTPUT.o`. It prints the verified CLIF and
writes one native function taking four pointers. Combine `mul_add`,
`mul_then_add`, `lt`, `select` and `shuffle` at both widths plus `from_u64`
and `from_u64_lanes` at width 64 into one shared library. The shuffle probe
takes the last lane from the other input. The two conversion probes compare
packed lowering with explicit lane extraction. Link the Linux probe with libm.

Run `python3 replay.py LIBRARY ../../core/front/fixtures/float-simd/words.jsonl`
from this directory, adding `--clif` for Cranelift. The caller passes words and
compares the bytes from the object. It performs no arithmetic or NaN repair.

## Matched arithmetic measurements

Compile `kernels.c` in three separate translation units with contraction
disabled. Use `-O0 -DREFERENCE`, `-O3` and `-O3 -DPACKETS`. Leave automatic
vectorization enabled on both optimized arms. Link the three objects with
`measure.c`. For the production x86 comparison use a v2 scalar object and a
v3 packet object. Use a v3 scalar object for the same-ISA control. On AArch64
compile both arms for the same target. The reference checks every output
before timing. Setup and validation are outside the measured interval.

The CSV columns are operation (0 GEMM, 1 radix-2, 2 dot, 3 negative squared
L2), rows, inner dimension, columns or input length, base offset, paired trial,
arm (0 scalar, 1 packet), repetitions and total nanoseconds. The paired order
alternates. GEMM starts each result at positive zero and visits k in ascending
order. Score reduces eight residue sums before processing the tail.
