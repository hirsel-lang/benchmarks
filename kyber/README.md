# Kyber live-query benchmark for Hirsel

This suite ports the [Kyber workloads at 57afb854](https://github.com/reylosql/kyber/tree/57afb854e19bf804e16a1bd00e59c75474cf68cb/kybersql/bench/rooms) to two Hirsel Places. A generated SDK client writes to the Store. An independent client observes Runner live queries. The server maintains the ranking and joins. The driver uses its own model solely to check results. Upstream oracle code is covered by [the Kyber MIT license](harness/LICENSE-kyber).

## Run from the repository root

Use Node.js 25.2.1 or later with native WebSocket, Git and a Hirsel kit containing `hirsel-build.json`, the worker, core packages and native runtime. No npm install is needed. The tested kit path is the default.

```bash
export HIRSEL_BIN=/path/to/hirsel
bash kyber/scripts/run-local.sh
node kyber/harness/verify.mjs kyber/results.json
```

[Local configuration](config/local.json) keeps all datasets, writer counts, rates and correctness checks. It uses one round, 250 ms schedules, three isolated writes and measured renames, two measured wire changes and 500 ms contention windows. This produces **functional evidence only**. Never time a public comparison on turbo2-sam. Both the local and remote scripts run offline verification automatically. Append `--serial` to include single outstanding round trips without pauses. The default matches upstream `BENCH_NO_SERIAL=1`. For custom local sweeps edit the ascending rate arrays in the local config, retaining 60 Hz and an integral number of slots per window.

Each invocation replaces `kyber/results.json`. Preserve the previous summary before another run. Archives remain under `kyber/results/raw/<run_id>/`. The driver builds each native Place and generates its typed bindings offline in a private directory under `kyber/out/`. It creates an issuer per Place. Each of the 19 trials gets a new directory, initializes the Store with `place --kyber-directory --hirsel-install`, then starts `place --kyber-directory` with that directory as its working directory. Both use a 128 MiB Place allowance. Before seeding, the driver checks the manifest, live O_DSYNC journal and direct loopback listener using Linux procfs. It stops the Place after the trial. A managed dev seat uses object storage and cannot attest the Directory contract.

A trial is one workload round for a given arm, writer count and wire operation. Each ranking sweep keeps its warmup, isolated, optional serial and rotated scheduled phases on that same fresh dataset.

For standalone development, run `./smoke.sh --init` in each Place directory before `./smoke.sh`. This creates or checks the ignored local issuer files. The matrix creates its own issuers in the disposable work directory.

## Dedicated and hosted runs

Use a clean checkout, matching deployed Place sources and kit, and a dedicated measurement client. Both Places must serve the same server host for the entire run. Use the complete Runner WebSocket URL and provide tokens with the benchmark mutation grant through the environment. `HIRSEL_TOKEN` is the fallback for both per-Place tokens. Keep secrets out of URLs and archives.

```bash
export HIRSEL_RELEASE_TAG=v0.6.0-pre
export HIRSEL_FRESH_STORE=/opt/bench/bin/provision-empty-hirsel-store
export HIRSEL_LEADERBOARD_TOKEN="$(cat /run/secrets/leaderboard-token)"
export HIRSEL_ROOMS_TOKEN="$(cat /run/secrets/rooms-token)"

# Self-hosted pair on a dedicated private network
export HIRSEL_LEADERBOARD_URL=ws://bench-server:8101/hirsel
export HIRSEL_ROOMS_URL=ws://bench-server:8102/hirsel
bash kyber/scripts/run-hosted.sh self-hosted-paired

# Hosted deployment with TLS
export HIRSEL_LEADERBOARD_URL=wss://leaderboard.example.org/hirsel
export HIRSEL_ROOMS_URL=wss://rooms.example.org/hirsel
bash kyber/scripts/run-hosted.sh hosted
```

Use native builds of the same standalone packages as the client harness. The provisioning executable must use a distinct Store directory for each trial, perform the install and start steps above, and route the dedicated endpoint to the new loopback listener before replying. For each deployed Place, mount the trusted Ed25519 public key set at `issuer/public.jwks`. Use the issuer, audience and mutation subject specified in the Place’s `auth.hirsel`. Keep the signing key outside the deployment. Ensure the Rooms endpoint supports at least 65 simultaneous WebSockets for the largest watched trial.

Replace the example hostnames, secret paths, release tag and provisioning executable with your deployment's values. [Paired](config/self-hosted-paired.json) and [hosted](config/hosted.json) each run 61 trials. Never combine runs from different machines or topologies.

**Remote storage contract.** An existing endpoint alone cannot prove storage freshness. The deployment operator supplies the executable named by `HIRSEL_FRESH_STORE`. Before each trial the harness invokes it with three arguments, the Place name (`leaderboard` or `rooms`), a random nonce and the target URL. It must provision a new empty Directory Store for that endpoint, wait for readiness, and emit one JSON object on stdout with these fields.

| Field | Required value |
| --- | --- |
| `nonce`, `fresh_storage`, `storage_id` | Echo the nonce, return boolean true and a unique physical generation identifier |
| `hirsel_commit`, `hirsel_bin_sha256` | Actual deployed source commit and binary SHA-256 matching the client kit |
| `server_host` | Object with `hostname`, `cpu_model`, positive integer `cpus` and `memory_bytes`, and `kernel` |
| `durability` | Deployed contract matching the object printed by the command below |

```bash
node --input-type=module -e 'import {durability} from "./kyber/harness/verify.mjs"; console.log(JSON.stringify(durability))'
```

Deployment-specific provisioning and its truthful attestation are external prerequisites. A new random identifier on a reused Store is invalid. The harness refuses missing, stale or repeated attestations. It does not erase a remote database or deploy code. Run only on endpoints reserved for this benchmark.

## What is measured

Every timing is from one client process using monotonic `performance.now()` in milliseconds. There is one observer session for watched trials and one independent session per writer. Reconnects and ended subscriptions fail the trial. A single observer dispatches each SDK batch by subscription handle. During scheduled ranking and concurrent owner writes, Runner can fence a superseded publication and reset the session. The trace records each SDK Gap and its invalidated handles. The observer reopens invalidated owner queries in batches of 64 on the same connection. Writes continue during recovery. The query count is the requested set, which must be fully live at each phase boundary. During a reset some results are temporarily unavailable. Unversioned SDK cache restores never count. Each handle must receive a current Complete before the phase can finish. Unchanged restored owner images are validated and counted separately from deliveries. Ordinary repeated owner images, gaps outside these phases and incomplete recovery fail verification. A recovered transaction awaits durable Directory journal commit before Runner releases either the reply or the live result. The driver measures TCP connect time 50 times before each trial, excluding TLS handshakes. Network summaries pool those probes. Latency distributions pool samples across rotations using min, nearest-rank p50, p95, p99 and max. From-send ends on the verified arrival. Write latency ends on the mutation reply. Reply-to-result subtracts reply time from arrival time and can be negative when the observer wins the race. Both `reply_to_board_ms` and `reply_to_last_room_ms` retain signed finite deltas, including negative medians. Elapsed send-to-result and send-to-reply times must remain nonnegative.

* **Leaderboard** starts with 1,000 players in league 7. Eight warmups precede 100 isolated writes with 20 ms pauses, then four seconds per rate at 60, 120, 240, 480, 960 and 1,920/s across five rotations. Each three-step cycle promotes a challenger, promotes a ladder player, then demotes the challenger. Every top ten must be exact in score-descending, id-ascending order, including the return of rank 11. Repeated or regressing single-writer snapshots fail.
* **Multiwriter and saturation** use three rotations. Eight writers route a player to connection `id % 8` and exercise 240 through 1,920/s after 20 isolated writes. Saturation uses 10 isolated writes and 480, 960, 1,440, 1,920, 2,880 and 3,840/s with one and eight writers, plus 5,760 and 7,680/s with eight. Each intermediate result must be possible in the unsettled write window, including all omitted players. Each observation can credit at most one write. Reordered snapshots are counted. After replies drain, the exact final board must arrive, with a 250 ms quiet check for ambiguous concurrent bursts.
* **Delivery** counts every offered slot. At 64 outstanding replies (256 in saturation) the slot counts as backpressure. A slot at least one full interval and one millisecond late counts as late. Both are dropped slots. Sent writes without individual delivery credit are reported as coalesced or uncredited. Delivered percent divides credited writes by offered slots. Updates/s divides credits by elapsed time including drain, with a floor of the scheduled duration. Gaps use arrival order within each trial. The 60 Hz metrics count distinct nonempty 1/60-second buckets in the scheduled window and report their percent and rate. Ceilings select the highest rate meeting 99%, 95% or 50%. Upstream's `>` at the last 50% point denotes an unobserved ceiling.
* **Rooms** verifies all 30 ordered message IDs, names and 64-byte bodies in each of 1,000 subscriptions opened in batches of 64. One unseen author must produce no change. Five warmups precede 100 renames per round over five rounds. Each rename must deliver exactly three changed rooms, leaving 997 quiet. Latency ends at the last affected room. All rooms must converge after 250 ms.
* **Wire bandwidth** starts from 5,000 players and checks every row on leader demotions at sizes 20, 100 and 1,000 and first-player renames at size 1,000. Three rotations each use five warmups then 25 changes with 20 ms pauses. Inbound bytes per change use the observer socket's `bytesRead` via `net.client.socket` and separately WebSocket message payload bytes. The socket count must remain one. The query returns the whole ordered value. Reported bytes reflect that encoding.
* **Unwatched overhead** compares zero and 1,000 active room queries while updating an unrelated 1,000-row table in the same Store. After 20 warmups, 200 isolated writes with 5 ms pauses and four seconds at 1,000/s measure reply percentiles and sustained throughput across three rotations. Any spurious notification fails.
* **Contention** compares zero and 1,000 owner queries on 10,000 watched items at 1, 8, 32 and 64 writers. Each writer updates disjoint rows for four seconds after ten warmups. Three rotations report completed writes/s, commit reply p50 and p95, active query count and deliveries. Watched runs require changed results and exact final owner values.

PostgreSQL-only `plain-replica` and `plain-logical` WAL settings are represented by null `pg_plain_replica` and `pg_plain_logical`. The `pg_notify_trigger` arm is also null. Hirsel has no PostgreSQL LISTEN/NOTIFY exclusive lock. Each control includes a `postgres_only_scope_note`.

## Evidence and refusal

```bash
node kyber/harness/test-verify.mjs
node kyber/harness/test-verify.mjs --manifest  # also checks native verdicts and manifests
node kyber/harness/verify.mjs kyber/results.json
make -f tools/Makefile build
target/judge kyber < kyber/results.json  # public reporting gate, refuses local runs
```

The offline verifier needs only Node and the checkout. It checks the pinned commit, tier, subject and release, harness commit and dirty state, host pairing, clock, durability, network, backpressure and complete rotated plan. It checks each repository-relative gzip JSONL path, byte count and SHA-256. It replays seed batch receipts, sends, skips, replies and complete snapshots, verifies final convergence, and recomputes every metric. It exits nonzero with a JSON `refusal_reason` on any mismatch. Failed driver runs retain a refused summary and any captured traces. Synthetic tests use in-memory evidence only.

The runner writes `hirsel-kyber/results/1`. A successful local run has `output_verified` and `validation_passed` true and `public_reportable` false. The [public schema](../schema/kyber-results.schema.json) and [reporting validator](../tools/judge/kyber.hirsel) deliberately exclude that tier. Generated results are ignored by Git. Public reporting requires archiving the summary **and** every referenced raw file at its recorded repository path and passing the reporting gate.
