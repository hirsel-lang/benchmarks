# Synthetic profiles on Linux x86-64

Run from this directory with a fresh `build` directory. Set `H` to the native
compiler and `CPU` to one allowed logical CPU. The driver requires read-only
executable images and verifies the release plan against the Direct ELF digest.
The Exec policy pins both images. Keep the build response with the output.

```bash
set -eu
export HIRSEL_MAX_JOBS=2
mkdir -p build
"$H" build hirsel --release --json -o build/synth-hirsel >build/build.json
rustc --edition 2021 -C opt-level=3 rust/main.rs -o build/synth-rust
chmod 555 build/synth-hirsel build/synth-rust
cat >build/exec.policy <<EOF
exec_v1.Policy(profiles: [
 ("hirsel", Profile(image: "$PWD/build/synth-hirsel", argv0: "synth-hirsel", args: [[Any, Any]], env: [], dirs: [("kit", "$PWD/build")])),
 ("rust", Profile(image: "$PWD/build/synth-rust", argv0: "synth-rust", args: [[Any, Any]], env: [], dirs: [("kit", "$PWD/build")])),
 ("perf", Profile(image: "/usr/bin/perf", argv0: "perf", args: [
   [Lit("stat"), Lit("--no-big-num"), Lit("-x"), Lit(";"), Lit("-e"), Any, Lit("--"), Lit("./synth-hirsel"), Any, Lit("sample")],
   [Lit("stat"), Lit("--no-big-num"), Lit("-x"), Lit(";"), Lit("-e"), Any, Lit("--"), Lit("./synth-rust"), Any, Lit("sample")]
 ], env: [], dirs: [("kit", "$PWD/build")]))
])
EOF
"$H" build driver --release --grant Args --grant Stdout --grant ReadOnlyDir=build --grant Tasks --grant "Exec=build/exec.policy hirsel,rust,perf" -o build/driver
taskset -c "$CPU" build/driver "--hirsel-exec=build/exec.policy hirsel,rust,perf" dry 1 >build/dry
taskset -c "$CPU" build/driver "--hirsel-exec=build/exec.policy hirsel,rust,perf" sample 1 >build/sample
```

If the build asks to read placement, review the two read-only paths
`/proc/self` and `/proc/sys/kernel` and include the displayed approval digest.
The driver takes mode and window count. On hybrid Intel hosts pin to a
performance core and append `core` after the window count to select the
`cpu_core` events. Use the actual perf executable path in the profile.

Each row first runs an untimed
check of both arms. Every decision and answer word travels in little-endian
order, followed by any emitted bytes. The driver compares the streams byte
for byte and checks the fold again on each H/R/R/H launch. Both programs
read their host and single-CPU affinity before and after the loop. A failed
command or incomplete file invalidates the run.

* `dry` executes the balanced windows and writes no timings.
* `sample` retains each batch duration in nanoseconds. The empty control
  alone emits 256 individual clock intervals per launch. Framing, dispatch and caller
  rows then run four more launches that time each operation. Keep the raw file.
* `tails` is diagnostic. It retains individual intervals for every row in
  input order, including outliers. Standalone caller windows list the parse
  pass first, then the apply pass.

Use `hirsel-perf inspect synth FILE` on a complete dry or sample file under
the data grant. Each line after the image header contains the mode, row,
window, host, CPU, operation count, fold, accepted items, duplicates, math
calls, selected destinations, emitted bytes, decision stream size in bytes,
then four arm and interval pairs. Framing, dispatch and caller lines in a sample file
add four pairs of per-operation intervals. The five work counts apply to the
caller. A dash represents an untimed launch.

Inspection prints ns per operation for both arms and their ratio. For framing,
dispatch and caller rows it adds the nearest-rank p99 over each arm's two
tail launches per window. A standalone operation is the sum of its parse and apply
intervals. Every tail interval includes the cost of reading the clock, which
`clock/empty` shows, so compare p99 between arms and not with ns per operation.
Inspection does not publish a sample. To record one, put a one-window sample
as `synth.txt` beside the host's `cpuinfo` in DIR and run
`hirsel-perf run synth --evidence DIR --commit SHA --host ID`.

Each sample row except the empty clock ends with `pmu-ic` and four triples
of arm, user instructions and user cycles in H/R/R/H order. The driver runs
`perf stat` over each whole batch launch, including startup, input preparation
and output. The internal timer covers the loop alone. Check and tail launches
contribute no counters. Both events must run at full coverage with positive
counts and runtime. Inspection divides each arm's independent minimum for
each event by its operation count. Ratios divide Hirsel by Rust.

## Reading the controls

The wide batches encode count and lengths in little-endian words. Low bits
0, 1 and 2 select one, two and four bytes respectively. Each record contributes
its encoded extent and last byte before the batch decision. The 64-record
case spans all widths. The short case omits the final byte. Validation only
records the count, final offset and decision.

The dispatch rows replay 4096 operations over two registers and a mutable
64-element table. Seven slots have identical operations. The eighth adds,
scales a wide product or selects a table entry. Every step records the
operation tag and the exclusive or of the two registers.

The table rotates on the next new key after a full generation. Rotation
crosses two boundaries and checks eviction. The collision and suffix inputs
share buckets. Sparse high IDs take a mixed-index path. A miss probes both
generations without inserting.

The caller stages `loop`, `parse`, `table`, `math` and `select` add one step at
a time. `loop` walks the prepared ids and folds each one without parsing, so its
answer and trace must equal those of `parse`. Subtract it from a stage to
remove the shared loop and fold cost. Stage rows are recorded and never gate.

The four fused rows validate a whole batch before updating the table. Each
accepted item takes the first-entry path once and the duplicate path once.
A selected destination emits one byte. Compare fanouts only within an item
count, and compare the constant fused loop with the runtime loop at the same
fanout. The driver requires identical decisions, work and bytes for runtime,
tagged and standalone calls. Equal work rules out a skipped path as the cause
of an inversion. Attribute any remaining difference with an image profile
before drawing conclusions about code generation.

The scaled pair rounds the first product up, saturates a linear expression
before scaling the second down, and saturates an unrepresentable quotient.
Both setup rows materialize all eight sparse indices. The selection rows
consume plans built before the timer starts.

The driver takes the Direct profile and image digest from the build response.
Check the actual clock route separately for each new kit, outside measurement. Direct uses the monotonic host clock and
Rust uses `Instant`. A libc clock call may complete through the vDSO.
A syscall trace of the empty row distinguishes kernel crossings.

```bash
for arm in hirsel rust; do
    strace -c -e clock_gettime taskset -c "$CPU" "build/synth-$arm" clock/empty dry
done
```
