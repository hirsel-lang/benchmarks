# Multicore workloads

The Hirsel package and live Go peer share the grain contract below.
Use the multicore family in hirsel-perf for selection, qualification and
publication. These are payload commands for inspecting one cell. The
[shared-host measurements](results/BASELINE.md) are diagnostic.

## Reproduce one cell

From the benchmark checkout, use an installed release compiler and Go
1.25 or newer. Keep the same grants across widths and pass the root limit
explicitly with the entry. Select one logical CPU per physical core in
one hardware class before launching either process. The example uses
eight efficiency cores on a particular i9-13900. Check the actual mask,
SMT siblings, available cores and topology on your host.

```console
mkdir -p target/multicore
HIRSEL_MAX_JOBS=2 hirsel build bench/multicore/hirsel --release \
  --entry local/multicore@1/regimes/main --set build.root_limit=1073741824 \
  --grant Args --grant Tasks --grant Clock --grant Stdout --grant Stderr \
  --grant ReadOnlyDir=. --grant 'Net=Listen 127.0.0.1/32 1024-65535' \
  -o target/multicore/direct
GOMAXPROCS=2 go build -p 2 -o target/multicore/peer bench/multicore/go/runtime.go bench/multicore/go/regimes.go bench/multicore/go/sockets.go
timeout 30 taskset -c 16-23 target/multicore/direct independent256 1 640 evidence
timeout 30 taskset -c 16-23 target/multicore/peer independent256 8 1 640 evidence
```

The general pool derives its width from affinity. Go sets GOMAXPROCS
from the second argument. Direct accepts `CASE COUNT GRAIN [evidence]`,
Go accepts `CASE WIDTH COUNT GRAIN [evidence]`. Use the same rounds and
total jobs at every width. The default stdout is `COMPLETED SUM` and a
newline. For grain rows, `evidence` prepends one newline-terminated
`ID VALUE STAGE` triple per completion in collection order. All fields are
unsigned decimal. Require IDs 1 through COMPLETED exactly once and check
each value, stage and the wrapping u64 sum. Never sort away duplicates.
Different senders may interleave. Both ports check per-sender order.

The stderr `kernel-ns=N` interval includes spawn, messaging, joins, output
collection and any source or timer reporting. Recomputing results and
writing evidence follow it. Whole-process counters include startup,
validation and teardown. Keep the intervals separate. Nonzero process
exit, invalid output, a watchdog expiration and a reported deadlock are
distinct failures. A partial set cannot qualify.

| CASE | Meaning of COUNT and GRAIN |
|---|---|
| serial, calibrate | COUNT successive seeds starting at 1. Subtract the zero-grain time from each 4,000-seed calibration and divide by 4,000. |
| independent16, independent256 | COUNT waves of 16 or 256 distinct units. Join a wave before the next. |
| coarse | COUNT seeds per each of 16 units. Compare 16 with serial 256 and independent256 1. |
| local16, arc_hub | Direct-only single-unit controls. local16 retains 16 tasks per wave. arc_hub measures unit-local sharing and adds one per share. |
| grain_spawn_join, grain_spawn_chain | COUNT consecutive joins on one or each of 16 chains. |
| spawn_tree | COUNT complete depth-six trees, 64 leaves per tree. |
| single_pair, pairs | COUNT exchanges on one or each of 16 pairs of capacity-one queues. The separate Go runtime ping_pong is unbuffered. |
| fanin, fanout | COUNT items per each of 16 producers or round-robin destinations, capacity 64. |
| pipeline | COUNT items through eight capacity-64 stages. Each applies GRAIN rounds, so stage is 8 and total rounds are 8 × GRAIN. All other grain rows finish at stage 1. |
| channel_hub | COUNT permits for each of 16 clients through a capacity-one broker and private grant channels. |
| balanced, skewed_burst, donors, shifted | COUNT identical-cost leaves distributed over 16, one, four or two successive producers. stderr reports source, count, launch-to-start and launch-to-final-join ns. |
| idle_burst, busy_burst | Warm up the pool and sleep 20 ms before COUNT 256-leaf waves. The busy case adds 256 high-ID seeds at 64,000 rounds in one competing unit. |
| timers, timer_compute | COUNT deadlines at 2 ms plus 1 µs per index. timer_compute adds the same 256 high-ID competing seeds. stderr reports mean and maximum wake lateness. |
| skew | 1,000 staggered sleepers with zero rounds, then COUNT hot-pair IDs at GRAIN. Report hot elapsed time separately. |
| stream, chase | COUNT power-of-two 64-bit words per each of 16 units and GRAIN full passes. Sequential or dependent traversal of a full-period permutation, including initialization. |
| matrix, matrix_negative | COUNT 256-square products at GRAIN 0. Both copy 16 left rows and a full transposed right matrix per unit. Every cell must match the independent polynomial expansion. The negative control also changes row 0, column 1 and requires rejection. Output is rounds and verified cells. |

The grain kernel applies xorshift64 shifts 13, 7 and 17 for 0, 64, 640,
6,400 or 64,000 rounds. One independent16 wave must sum to 136,
775165198865712977, 5530957477212872070, 8544098401616310247 and
7717620291084393135 respectively. `id_negative 1 0` checks a real wave,
replaces 1 and 4 by repeats of 2 and 3, and requires rejection despite
the unchanged count and sum.

## Participation, cleanup and tests

For a separate diagnostic capture, run `independent16 512 64000 probe`
and `local16 512 64000 probe` under the same mask. Between WORK and DRAIN,
take two snapshots of each thread's user ticks (field 14 of its Linux
stat file). Reject intervals spanning DRAIN. Subtract one tick per active
thread before comparing the sum with the elapsed monotonic interval.
Require at least two active threads and more than 1.05 CPU seconds per
wall second for the sustained pool witness. The local control must fail
that gate. DRAIN precedes a 250 ms quiet interval for an idle CPU check.
Exclude both diagnostic runs from timings.

```console
HIRSEL_MAX_JOBS=2 hirsel test bench/multicore/hirsel --all -j 2 --grant Tasks --test-timeout 300
GOMAXPROCS=2 go test -p 2 -count=1 bench/multicore/go/*.go
HIRSEL_MAX_JOBS=2 hirsel build bench/multicore/hirsel --release \
  --entry local/multicore@1/regimes/dedicated --grant Args --grant Tasks \
  --grant Cores=1 --grant Clock --grant Stdout --set build.workers=1 \
  -o target/multicore/dedicated
timeout 30 taskset -c 16,17 target/multicore/dedicated 16 640
```

Dedicated uses a split Cores grant and spawn_unit_on. It checks refusal
with the input returned while occupied, cancellation of an inbox waiter,
the loan after join, reuse and return to the ancestor. Keep this experiment
separate from the automatic pool. The benchmark changes no turn, polling,
admission or accounting policy.

## Applications and services

Direct accepts `binarytrees DEPTH`, `fannkuchredux N`, `mandelbrot WIDTH`,
`spectralnorm N` and `knucleotide FASTA`. Append `local` for the one-unit
task control. K-nucleotide copies the encoded THREE sequence per length
and spectral norm copies its input vector per block. Check the entire
text or binary PBM against a scalar answer. For the historical workload
definitions use the original benchmark revision fe49c70d.

Start `direct socket_server ROUNDS GRAIN PORT CLIENTS` or
`peer socket_server WIDTH ROUNDS GRAIN PORT CLIENTS`. After the listening
line, use separate generator CPUs for
`peer load WIDTH ROUNDS GRAIN PORT CLIENTS RATE DEADLINE_MS SLOW_MS`.
For a mix of one compute request in four use socket_mixed and load_mixed.
Use a file descriptor limit above CLIENTS on each process. The loopback
generator binds 127.0.0.2 and connects all clients before scheduling.
Independent writers use fixed intended arrivals and readers drain every
reply. SLOW_MS delays the first reader. Compare the entire server and
generator receipts. Inspect outcome counts, peak and final in-flight
work, drain time and nearest-rank p50, p95, p99 and max from intended
arrival. A writer more than DEADLINE_MS late counts as a generator miss
and invalidates the load point even if a reply subsequently arrives.

### Per-request service evidence

Append `--outcomes PATH` to `peer load` or `peer load_mixed` to write a
new file after drain. Use the service cell's `outcomes` path. Its parent
directory must exist. The generator refuses to overwrite a previous file.
Stdout still carries the count and checksum, and stderr the summary.

For the 64-socket and 1,024-socket service cells, respectively, use a
fresh server and evidence directory for each command. These examples set
10,000 arrivals/s, a 100 ms deadline and no slow reader.

```console
peer load 2 16 640 PORT 64 10000 100 0 --outcomes sockets64/outcomes
peer load 2 4 640 PORT 1024 10000 100 0 --outcomes sockets1024/outcomes
```

The first line is `deadline-ns D`. Each connection declares
`sender S OFFERED` in order from 1, with OFFERED equal to ROUNDS. Then
each scheduled request contributes one `ID SENDER OUTCOME LATENCY` line.
IDs start at 1 and rotate across senders in schedule order. Latency is
reply time minus intended send time in nanoseconds for `on_time` (≤ D)
and `late` (> D). It is `-` for `refusal`, `failure`, `timeout` and
`generator_miss`. A missed send remains a miss if a reply later arrives.
