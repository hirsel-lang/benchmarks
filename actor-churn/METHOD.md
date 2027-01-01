# Actor churn

Each platform handles the same schedule of short-lived stateful actors. One slot admits a new actor every 60 s. Each actor has a logical keyspace of 16 rows and upserts one 64-byte value every 10 s on average.

## Workload and measurement

`schedule.json` holds the parameters for both topologies. Build the seeded scheduler with `make -f tools/Makefile build churn-plan` at the repository root. Run `target/churn-plan 1000 < actor-churn/schedule.json > plan.jsonl` for the same subject-independent schedule used by the runner. Include `target/judge` and `target/churn-plan` in the host handoff.

- Slots fill evenly over a 60 s ramp, followed by 120 s of settling and a 300 s hold. An actor writes at creation and five more times, independently jittering each 10 s interval by up to 20%. At age 60 s it retires and a new actor takes the slot with a fresh key.
- Each write targets a seeded row in 0–15. Its value is the 64 ASCII bytes of the SHA-256 hex digest of `seed:actor:write`.
- The driver schedules writes against elapsed time. It queues when a session has yet to open and never waits for a preceding write's acknowledgement. The first-write latency includes opening or creating that actor.
- The denominator is all writes scheduled in the hold. A write fails when it is never sent, returns an error, goes unacknowledged, or acknowledges more than 1,000 ms after its scheduled time. An acknowledgement at exactly 1,000 ms passes. More than 1% failed writes disqualifies a cell. An empty hold, a missing session admission or a missing first acknowledgement also fails. The judge counts each planned write once. The opened count covers writes whose actor completed an open, including after a retry. The sent count requires a dispatch timestamp. Successful acknowledgement latency is recorded from both planned dispatch and the adapter call. Cold and warm distributions are reported separately.
- The sampler sums proportional and resident set sizes from `smaps_rollup` in the subject's cgroup every 5 s. Mean PSS per awake actor divides by the scheduled live actor count and includes the runtime baseline. The load generator and separate object store are outside that cgroup.

## Released clients

| Subject | Store and client | Retirement |
|---|---|---|
| workerd 1.20261223.1 | One local SQLite Durable Object per key. The Worker routes RFC 6455 JSON messages to that object's socket. | Close the socket and let workerd evict the idle object. |
| RivetKit 3.1.2 | One local-engine SQLite actor per key. The RivetKit client connects over WebSocket with its default BARE encoding. | Ask the actor to sleep and dispose the connection. |
| Hirsel (source-bound / released) | The actor package declares a 16-key `Table[u32, String]`. The packed actor entry also generates the SDK. The matched toolchain generates Runner WebSocket bindings (`hirsel sdk ts` and `hirsel sdk ts-protocol`). | A class child retains its Store when the host passivates it after client disconnect (`host.idle_ms`). |

The Hirsel arm always runs an explicit toolchain: `--hirsel PATH --hirsel-source-commit SHA [--hirsel-tag TAG]`. When the tag and commit equal the `pins.json` release, the receipt records the pinned release archive and the extracted binary's SHA-256; otherwise it records a source-bound build. Either way it records the freshly generated `hirsel sdk ts-protocol` subprotocol. The earlier `v0.4.4-pre` refusals (Dedicated template refused on an unapproved `Secret=sealed:churn_pin mac` grant; default-placement admission timed out) are preserved under `actor-churn/results/`.

### Hirsel's access path

The Hub creates each actor’s Place or finds the existing one. It publishes the Wire endpoint on the App’s suffix and returns the URL and credential. The client opens its Wire session directly with the actor.

- Neither side uses TLS, so neither number includes it. The Hirsel host runs with `host.edge.tls=proxy`, the setting for a host behind a proxy that ends TLS. No proxy runs in this test.
- Each connection includes one lookup at the Hub. The actor accepts the shared benchmark credential from the configured Hub origin.
- A session counts as open once the client reaches Ready, which matches RivetKit's `conn.ready`.
- Cold and warm writes are reported separately. A cold write also waits for the actor to be created and the session to open.

### Acknowledgement fairness

The acknowledgement boundary is the same logical boundary for both subjects, but it does not claim that every response waited for an individual disk flush.

| Subject | Promise made by an acknowledgement | Individual disk sync before that response |
|---|---|---|
| Hirsel | `transact_unrecovered` is returned after the Store journal commit. | Not promised by the protocol. |
| RivetKit 3.1.2 | The actor action response is returned after the SQLite operation returns from the engine. | Not promised by the protocol. |

The recovery trace records successful sync calls during the write phase. It does not support a per-acknowledgement fsync claim. Both recovery receipts must show all acknowledged rows matching after SIGKILL.

All actors and driver code here were written independently using the platform APIs. The logical workload parameters came from the public Rivet and workerd comparison's README and JSON workload files.

## Linux supervisor

`bench.py` and `apps/hirsel/subject.py` retain the host process controls. The
runner needs the spawned subject's host PID for cgroup accounting and signal-safe
cleanup of the subject cgroup. Direct currently exposes an opaque process
handle and lacks this cleanup facility. The native planner and judge run separately
from the lease and process controls.

Hirsel needs `sudo -n systemd-run` and `sudo -n systemctl` to delegate a system
service cgroup for each `hirsel host run` process and its Places. The service runs
as the invoking user and group so the host can enforce the declared memory limits.
The portable run uses the operator's own systemd manager instead and needs no root.
The store directory and all its ancestors must belong to the operator or root
and deny group and other writes for `hirsel login --local`. Setup builds the Hub
and actor recipes, checks both bindings with `hirsel deploy app.hirsel --plan --offline`,
then deploys the same App to each host before measurement. The board passes
`--start-load1 0.25` to require its stricter load threshold at the timed start.

## Single-host reproduction

Run on a Linux bazelbox with an NVMe-backed store directory, `systemd` user scopes, `taskset`, `strace`, Python 3.11 or later and the exact Node version in `pins.json`. Check the downloaded Node archive against that file, put its bin directory on `PATH`, and install the peer packages with the committed lockfiles.

```sh
make -f tools/Makefile build churn-plan
npm ci --prefix actor-churn/apps/workerd --ignore-scripts --no-audit --no-fund
npm ci --prefix actor-churn/apps/rivet --ignore-scripts --no-audit --no-fund
python3 actor-churn/bench.py --topology single-host --platform workerd \
  --actors 1000 --store "$STORE" --out "$OUT" \
  --subject-cpus "$SUBJECT_CPUS" --loadgen-cpus "$LOADGEN_CPUS" \
  --node "$NODE"
```

Use 250 actors for the intermediate diagnostic with the full schedule. The node binary path is explicit. Choose disjoint CPU sets from the shell's affinity and use the same sets, storage and actor count for matched peers. Use a fresh output directory and a fresh run name for each cell. The runner waits up to ten minutes for the shared test supervisor lease, checks for in-flight work and waits for load1 below 1. It checks load again before timed traffic and enforces a 20-minute drain window. Active work, an unavailable lease, failed recovery or high load yields a refusal. The hold also requires load-generator timer lag p99 of at most 20 ms and a maximum of at most 250 ms.

## Portable run

`workload.json` runs a short cell through Hirsel's portable runner, for tracking a gap between releases. It is not a publishable result: it takes no box lease and does not wait for a quiet machine.

```sh
bash hirsel-perf/run --workload /ABSOLUTE/PATH/hirsel-benchmarks/actor-churn
```

`portable.py` starts Hirsel or workerd in its own cgroup, plays `portable-schedule.json` for 50 actors with the same client, and prints latency, the group's counters per acknowledged write, kernel CPU time and peak memory. A cell requires all actors admitted and the same verified row contents on both platforms. It fails above 1% of planned writes unsent, failed, unacknowledged or late. The receipt keeps planned and actual send clocks for both create and warm writes. The portable readback does not test recovery across a crash. `off_cpu_ns` is the cell's wall time less the group's CPU time. It is a floor, because CPU time on two cores counts twice, and most of it is the schedule waiting to send.

Node and workerd are kept in `~/.cache/hirsel-bench-peers/actor-churn`. RivetKit has no portable cell.

The workerd pin moved from 1.20261202.1 to 1.20261223.1 because the older release crashed with a segmentation fault about 15 seconds into this cell, after the first actors retired.

## Durability

- `local-fsync` uses each subject's local storage. Before the workload, the runner writes two complete 16-row actors through the same client, traces successful sync syscalls, sends SIGKILL to the subject scope, verifies it is empty, then starts the subject against the same directory and reads back all 32 acknowledged values. The timed cell starts on a fresh directory without tracing. The drill shows process-kill recovery and observed sync calls. It does not simulate loss of host power or establish a sync-before-each-ack guarantee. Each receipt records the subject's acknowledgement contract.
- `object-store` requires a common MinIO S3 endpoint and hold-window request counts. Record the endpoint and counts in `s3.json`, the endpoint in `durability.object_store_endpoint`, and the MinIO release artifact in `peers`. The analyzer prices GET and HEAD at $0.0004 per 1,000, PUT, POST and LIST at $0.005 per 1,000, and DELETE at $0, projected over 730 hours. The pinned workerd Durable Object backend has local disk and memory options. The pinned standalone RivetKit engine uses its local depot. Hirsel class admission blocks the release's S3 run. The runner records a refusal for this arm on these pins.

## Azure topology and receipts

The [Azure configuration](infra/azure/README.md) defines 6, 12 and 24 subject-node tiers using the same workload definition. The Azure entry point checks formatting and validates the provider configuration locally.

From the repository root, `judge=$PWD/target/judge; (cd "$RUN_DIR" && "$judge" churn "$PWD" > receipt.json)` reproduces a `hirsel-benchmarks/receipt/1` from a run directory. The receipt includes software versions and artifact checksums, host and gate readings, the command and raw file checksums. A refusal with no timed data has no metrics. The top-level manifest generator reads committed evidence and admits matched peers only alongside a qualified run on the requested Hirsel release.

## Churn driver diagnostic

The single-host fair arm uses one Node process and the released adapter. To check
its headroom at the same offered rate, use `--loadgen-shards N`. Each process
loads a disjoint actor shard from the same plan and uses the same epoch. The
receipt identifies the sharded configuration separately and applies the timer-lag
gate to every shard. This experiment compares scheduler and SDK overhead under a
fixed churn schedule. It does not estimate a maximum throughput.

Build the Linux sampler with `make -f tools/Makefile counters` at the repository root before a counter run. Include `target/counters` at the same relative path in the host handoff. The sampler reads the selected block device, cgroup CPU usage and main thread ticks at both ends of the window.

On bazelbox-02, use `--measure-device nvme0n1` to attach hold-window CPU and
whole-device write completions to either receipt. Throughput counts successful
acknowledgements completed in the hold. Latency retains the scheduled-in-hold
cohort and the existing start-to-ack percentile definitions.

If cold assembly exhausts Hirsel's launcher admission budget, set
`--hirsel-predeploy-admission-ms` for the setup launchers outside the box lease.
The receipt records the override separately from the launch settings used by
the recovery drill and the timed cell.
