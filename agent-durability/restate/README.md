# Can Lash sustain a parallel workflow for two hours?

This is a **single-host W4 and S2** port of Restate's
[durable execution benchmark](https://restate.dev/blog/durable-execution-benchmark).
Each request starts eight child workflows on distinct branch processes.
Each child commits three 128-byte step results in order. The parent returns
the eight final results in branch order after persisting the join.

Run the same load against two implementations.

- **Hirsel Store** uses a directory-backed Store and waits for durability
  after each step. An accepted parent stays pending until its join commits.
- **Lash** keeps the same Hirsel parent and runs each branch as a real Lash
  turn with three transactional tools. A deterministic in-process model
  requests the next tool after observing the previous result. This includes
  prompt management, triggers and turn settlement. It has no model inference
  time, API bill or network dependency. See the [worker protocol](lash/).

Each profile has six parent and twelve branch **processes** and three
co-located load generators. A Go coordinator accepts loopback HTTP, routes
IDs deterministically, sends all eight commands concurrently over pipes,
validates every result and coalesces in-flight duplicates. Durable state and
step execution live in Hirsel. A restart re-dispatches pending parents.
Previously committed steps and joins return their saved results.

The reference uses three AWS availability zones, replicated writes, separate
load generator nodes and a much larger application tier. These local runs
measure single-machine durability and queueing. They cannot establish a
speed ranking against the published cluster numbers or zone failover.

## Build

Use Linux with `/proc`, a 100 Hz user clock (`getconf CLK_TCK`), Git with
SHA-256 repository support, GNU Make, Go ≥1.27.3 and a Hirsel kit with the
locked libraries available. The measured Linux x86-64 build used Go 1.27.5
and Hirsel `e80c521c611763cd6e103f748e1e6b9e3d3a6356`.

```bash
export RESTATE_SRC=/absolute/path/to/durable-execution-benchmark
export LASH_SRC=/absolute/path/to/lash
export HIRSEL=/absolute/path/to/hirsel
make check
```

The build reads these commits with `git archive`. It never switches either checkout.

| Source | Revision | Use |
| --- | --- | --- |
| [restatedev/durable-execution-benchmark](https://github.com/restatedev/durable-execution-benchmark) | `33562bede4b87316611bc4f825ac9ac840c342bfcf5d66c4929d869f3dd1b8f9` | Apache-2.0, unmodified `loadgen/` and [workload specification](https://github.com/restatedev/durable-execution-benchmark/blob/33562bede4b87316611bc4f825ac9ac840c342bfcf5d66c4929d869f3dd1b8f9/WORKLOAD.md) sections 2–3, 6 and 8 |
| [hirsel-lang/lash](https://github.com/hirsel-lang/lash) | `94e6a0e704bd956ec1d2796f3a26d349798b92b6` | Harness and initial dependency lock |

`make native` builds just `worker`, `w4` and `loadgen`. The Lash build adds
`lash-child`. Use `PACKAGE_STORE=/absolute/path` for an explicit verified
library store. The build defaults to offline Hirsel resolution. If the
store lacks dependencies, populate it with `hirsel lock` in the pinned
Lash checkout or use `make LOCK_FLAGS= lash-child` to allow resolution.
The generated two-member lock must match the pinned SHA-256 before building.

`make check` interrupts disposable Store workers after zero, one, two or three
committed child steps, reopens them and checks that only missing work executes.
This includes 64 independent commands with different progress in the same
group. The tests also cover simultaneous duplicate requests, replay after
reopening both implementations, interrupted holds, the tail limit and
client lag classification.

## Run

Copy the contents of `target/` to an idle Linux machine and work from that
directory. Each invocation needs two new sibling directories. Keep results
and disposable Stores on separate paths. Use a disk that supports durable
writes. Never run two profiles concurrently on one measurement host.

```bash
# Short smoke test. These measurements do not set a maximum.
./w4 -mode probe -rate 10 -duration 15s -child ./lash-child \
  -out lash-check -data lash-check-db

# Compare one command per transaction with the default on fresh Stores.
./w4 -mode probe -rate 225 -probe-warmup 5s -duration 30s -group 1 \
  -out serial -data serial-db
./w4 -mode probe -rate 225 -probe-warmup 5s -duration 30s \
  -out grouped -data grouped-db

# Independent peak search and full two-hour soak per profile.
./w4 -mode experiment -rate 15 -child ./lash-child \
  -out lash -data lash-db
./w4 -mode experiment -rate 150 -out store -data store-db
```

`-rate` chooses the first ramp step. The reference point is always 10 workflows/s.
Budget several hours per experiment. Keep logs even for failed points.
For separate invocations use `-mode peak`, then `-mode s2 -peak lash/peak/peak.json`
with the same binaries, host, worker counts, `-group` and `-child` settings. Modes `low`
and `high` use the same peak file and measure five minutes at 100/s and
75% of peak respectively. Every invocation uses new `-out` and `-data` paths.

## Compare with local Restate

For a single-node control, use a disposable Linux x86-64 machine with eight
cores, a disk that honors sync, Node.js 26.15.1 and the same `RESTATE_SRC`.
The server comes from the pinned upstream EBS image. Extracting it never
starts a container. The optional target checks the server digest and builds
the two original TypeScript services using their npm lock.

```bash
image=ghcr.io/restatedev/restate:1.8.2-rc.1@sha256:22a69e8ffc97d0a2ee5266e2a7af8b17823cbc029a8060c0b5eb1bdda143f2ba
docker pull --platform linux/amd64 "$image"
(
  set -eu
  scratch=$(mktemp -d)
  cid=$(docker create --platform linux/amd64 "$image")
  trap 'docker rm "$cid" >/dev/null; rm -r -- "$scratch"' EXIT
  docker cp "$cid:/usr/local/bin/restate-server" "$scratch/server"
  RESTATE_SERVER="$scratch/server" make peer
)
make native
cd target
./w4 -mode probe -restate ./peer -rate 225 -probe-warmup 15s -duration 60s \
  -out restate-run -data restate-data
./w4 -mode probe -rate 225 -probe-warmup 15s -duration 60s \
  -out store-run -data store-data
```

Run each pair on one idle, isolated host with no public ingress. The
upstream Node apps listen on 9080, 9081, 9464 and 9465. The local server
uses its default ports including 8080, 9070 and 5122. Reverse the order
for the next pair and choose fresh directories. Inspect
`probe/probe/evaluation.json` under each output directory.

Both probes use a new data directory, six parent and twelve branch
processes, three identical arrival streams, seed 1 and the same time
and tail checks. The Restate probe uses its HTTP/2 transport with a scope
per request. It requires replication one and WAL sync, and records the
effective config, service registrations and step counters. The two
`StepCounts` entries are the parent and branch counter deltas. A valid
run requires zero parent steps and exactly 24 branch steps per success,
including warmup. The Store probe also scans retained rows and joins.

This compares two applications on one machine. Restate includes the generic
engine, Node services and HTTP/2 calls. The Store version specializes the
workflow and uses pipes between local processes. Neither probe tests
multi-zone replication, failover or two-hour stability.

## Which writes can share a transaction?

Each worker starts as soon as it has a command. It takes up to `-group`
commands already queued for the same Store (default 64). It never waits
for more work. An accept and its join cannot share a group. A branch
can contribute at most one step to a transaction. The worker waits for
`store.durable` before advancing to the next step, releasing a dispatch
or returning a join. An interrupted group resumes from each branch's own
saved step. Separate Lash child processes still run one turn at a time.

`evaluation.json` records `Commands` and `Groups` for parents and children,
including warmup. Their ratio describes work per message. A group of new
branches still needs **three** durable transactions, one per step.
The counts do not measure disk syncs. Use `-group 1` to disable grouping.

## What counts

- For the Store and Lash runs, the stock generator's `--system dbos` selects the HTTP transport and the
  `POST /w/fanoutRemote` endpoint. The DBOS server and PostgreSQL are absent.
  Raw reports retain that transport label. Identify the implementation by
  the worker hashes in `manifest.json`.
- Three Poisson arrival streams split the target equally. Latency starts
  at scheduled send time, including queueing and retries. A workflow counts
  once. Each success represents 8 child executions and 24 durable steps.
- Peak starts with 30 seconds of warmup and a 60-second reference interval.
  The tail limit is the larger of 1 second and 10 times reference p50.
  The ramp grows by 1.5× until it fails. Confirmation and up to three
  bisections use 10-minute holds. The highest passing hold is the peak.
  A short overload extension can fail without changing that peak.
- S2 resets the Stores, warms up for 60 seconds and offers the nearest
  whole rate to 70% of peak for **eight consecutive 15-minute windows**.
  Each must have every request succeed, no drops or unfinished requests,
  and the largest of the three per-generator p99s at or below the limit.
  Merged p99 is reported separately. Inspect `Pass` even on exit zero.
  Each generator must cover the measured interval. A partial hold with
  the correct planned duration still fails.
- Saturated generators or invalid step counts invalidate the measurement.
  The driver checks the reference lag and CPU criteria using Linux process
  counters. Its quiet checks observe a stationary step count, no requests
  in flight and four successive one-minute CPU readings 15 seconds apart.
- Every run keeps deduplication keys, all step results and all joins until
  the final audit. Records do not expire. Delete the disposable directories
  after the audit. This covers the measured interval, without testing the
  published deployment's 24-hour expiry policy.

## Evidence

With jq 1.7, read either the output of a completed experiment or the
published December 2026 reports directly from the pinned Restate repository.

```bash
make report RESULTS=/absolute/path/to/lash > lash.json
make published > reference.json
```

For a separate `-mode s2` invocation, also pass `PEAK=/path/to/peak/peak.json`.
Both readers score the original three-instance histograms and compare those
scores with the recorded verdicts. The local reader checks the final Store
audit and emits per-window resource use. It aligns CPU and disk samples
to the earliest generator start and the planned duration. The AWS reader
checks the published execution counters. The two outputs describe different
deployments. Compare each to its own peak and latency limit.


`manifest.json` pins the binaries and host. `peak/peak.json` contains every
search point including failed points. `s2/result.json` contains all eight
windows. Each point also has `merged/report.json`, `merged/intervals.csv`,
the individual generator logs, `evaluation.json` and `metrics.jsonl`.
The latter samples coordinator plus worker CPU, summed RSS and cumulative
Linux `write_bytes` once per second, and logical Store file sizes every
15 seconds. Generator CPU is separate. Process writes include filesystem
effects and differ from retained Store bytes.

`retention.json` in each phase is written only after a scan of all workers
checks the persisted rows. For S2 the scan includes the 60-second warmup.
Use measured windows alone for rates and latencies. One missing result,
unfinished branch, corrupt payload, unjoined parent or execution-count
mismatch fails the audit.
