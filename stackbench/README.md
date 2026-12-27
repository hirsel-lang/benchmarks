# Hirsel on StackBench

This directory prepares one local study with the [upstream StackBench appliance](https://github.com/clockworklabs/SpacetimeDB/tree/5c35bf8d33ec8566dab439035e1adacbd672d089/tools/stack-bench). The public board does not identify its exact source revision. The pinned checkout supplies the campaign compiler, feature graph, application contracts, fixtures, grader and scoring.

The Hirsel plan uses native Codex with GPT-6.3 Astra at medium effort. It keeps the leaderboard preset's three independent attempts, first three ecommerce depths, progressive selection, retained contracts and zero repairs. The standard short-context price table drives normalized costs. Each attempt has the preset's 240-minute and USD 100 normalized limits. Running that campaign requires separate spending approval. [Live attempts](#run-a-live-attempt) use the same prompts, progression and grader with other models.

Read the [comparison protocol](COMPARISON.md) before collecting measurements.

## Compare a reference app or kit edit

On a Linux amd64 worker with [these prerequisites](#prepare-and-check-offline-and-live-behavior), run `./setup.sh` once before editing. For a new Docker daemon, pull the pinned browser once with `docker pull mcr.microsoft.com/playwright:v1.62.1-noble@sha256:c091b21d9fae78c76e85cd4356431e9b018402f172a214fc7d7a5e9a7e29d8ac`.

```sh
node loop.mjs
node loop.mjs --candidate-kit /path/to/kit --repeat 2
node loop.mjs --candidate-app /path/to/edited-reference
node loop.mjs --negative
```

The first command compares the installed reference in `.upstream` with the working `reference-app/`. Edit that directory and rerun. Missing clients come from the installed reference. Both sides default to the complete kit directory in `HIRSEL_KIT` or `~/.cache/hirsel/self-host`. Use `--baseline-app` or `--baseline-kit` to change the starting point. For a kit-only comparison, keep the app sources identical.

Each pair runs baseline then candidate with fresh app, browser and native Store containers and a new volume per sample. BuildKit reuses unchanged layers. The baseline kit resolves the installed Store lock offline in the run directory. Both kits build that same copy with `--release --offline --frozen`. Incompatible locks stop the run.

Read the catalog p50 and p95 deltas as candidate minus baseline. Negative values mean faster responses. Each sample warms eight requests, then times 100 sequential `GET /api/items` requests through JSON decoding and verifies names, prices and stock against the recipe fixture outside the timer. The upstream ecommerce L3 grader then runs `901a`. It changes Desk Lamp East stock from 55 to 5 and checks that the open storefront updates without a reload. Grade time includes a fixed four-second wait.

The loop prints the path to `runs/loop/<id>/`. It keeps the frozen Store input, original grade artifacts and a `summary.json` with input hashes, individual timings and deltas. A failed or unmeasured check exits nonzero and withholds deltas. `--negative` disables polling in a temporary candidate and succeeds only when the upstream mutation classifier reports `CAUGHT`. This model-free probe produces no campaign score.

## Prepare and check offline and live behavior

Use Linux amd64 with Git, Node.js 22.14 or newer, pnpm 10, Docker with BuildKit and Compose. From this directory run the following commands. Setup fetches source and packages, registers the Hirsel adapter, Store, ecommerce L3 reference application and mutation manifest, creates a clean local commit in the ignored checkout, and runs the plan and audit checks. It accepts a local Git clone as its optional first argument.

```sh
./setup.sh
node .upstream/tools/stack-bench/dist/src/references/reference-fixtures.js
node .upstream/tools/stack-bench/dist/commands/check-calibration.js
node .upstream/tools/stack-bench/dist/commands/check-mutations.js --quiet \
  --app .upstream/tools/stack-bench/reference-apps/ecommerce/hirsel \
  --mutations .upstream/tools/stack-bench/grader/mutations/hirsel-ecommerce.json
node .upstream/tools/stack-bench/dist/commands/qualification-cli.js status \
  --track ecommerce --level 3 --recipe ecommerce.progression-catalog
export HIRSEL_KIT=/absolute/path/to/kit
./check-kit.sh
node check-data.mjs
node check-observer.mjs
node check-fault-boundary.mjs
node check-qualification.mjs
```

`check-qualification.mjs` runs every part by default. Name `null` or `live` to run one part, so both can run side by side on a host with spare cores.

The kit must be a complete `0.6.0`-line Linux installation that supports running a root-owned kit (`0755`/`0644`) as non-root UID `10001` (commit `c23d6aa25e9` or newer) and ships embedded offline documentation via `hirsel explain index` / `primer` / `cookbook` and `hirsel inspect`. Keep its version and SHA-256 with the run record.

- `check.mjs` (invoked by `setup.sh`) audits that only Hirsel adapter, Store, guidance, plan, and Hirsel reference/calibration registrations differ from upstream `5c35bf8d`; scenarios, graders, scoring, and all other stacks stay identical. It also runs synthetic passing/failing progression checks (113/113 vs 0/113, 27-feature denominator preserved).
- `check-kit.sh` verifies an isolated non-root (`UID 10001`), read-only, `--network=none` kit check, `hirsel explain`, `hirsel inspect`, and `hirsel build --offline`.
- `check-data.mjs` verifies the Hirsel Directory Store HTTP/CAS boundary, auth, malformed write refusal, stock ambiguity refusal, order readback, drain probe, forced restart durability, native `hirsel store rows` CLI readback, stale lease rejection, and reset.
- `check-observer.mjs` verifies the observer through upstream `grader/grade.js` and an isolated Playwright browser container (`browser-pipe.js` + `browser-network-proxy.js`): real-app signup proves Store use (`proveHirselUse`) and external `setHirselStock` updates propagate live (`901a`), across reload (`901b`), and across offline/reconnect (`901d`), while a separate-container decoy ignoring `DATABASE_URL` fails provenance and fails `901a`, `901b`, and `901d` even after the real Store is mutated.
- `check-fault-boundary.mjs` verifies separate-container database and application `SIGKILL` crashes under upstream's 16-request burst (`progression-checkout-crash.json`, `910a`/`910b`), proving pristine pass with `outstandingAtFault > 0`, `KILLED`/`QUIET` process receipts, `applicationFreeze`, and `databaseDrain.settled === true`, plus negative/unmeasured controls for interrupted commit (`checkout-crash-integrity` -> `CAUGHT`), lost acknowledged state (`checkout-crash-durability` -> `CAUGHT`), missed fault window (`ActionInconclusive`), failed Store observer (`ActionHarnessFailure`), stale lease rejection, and missing UID `10001` listener rejection.
- `check-qualification.mjs` verifies `ecommerce` L3 + `ecommerce.progression-catalog` structural gates (113/113 checks, 177/177 points, 162 unique mutations), runs a live empty-404 null control across all 80 ecommerce L3 suites via upstream `analyseNullReports` (0 false passes), and runs live separate-container pristine + seeded-bug `CAUGHT` mutation probes across core, pricing, concurrency, cancellation, transfer, and external-sync suites.

None of these verification scripts run a model or spend API credits.

## Run a live attempt

[attempt.mjs](attempt.mjs) runs one attempt from the first level to the last. A model codes in upstream's agent image with upstream's container limits, then hidden checks grade copies of the app in parallel shards. It keeps the plan's progressive selection, retained contracts and zero repairs. Scores come from upstream's `progressionEngine`.

Build the agent image once from `.upstream/tools/stack-bench/container` with the kit as its `hirsel` build context. Start [relay.mjs](relay.mjs) on the machine that holds the model credential and forward it to the Docker host as a Unix socket:

```sh
export STACKBENCH_RELAY_TOKEN=$(openssl rand -hex 32)
node relay.mjs --upstream https://gateway.example --key-file KEY --log relay.jsonl --allow MODEL
ssh -N -R /private/dir/relay.sock:127.0.0.1:18317 docker-host
```

The coding container receives the random token and never the credential. The relay accepts only the allowed models and logs status, served model and token counts for each request, without bodies.

```sh
node attempt.mjs --model claude-opus-5-6 --relay-socket /private/dir/relay.sock --image IMAGE --out runs/NAME
node attempt.mjs --model gemini-helium-high --opencode /path/to/opencode --relay-socket /private/dir/relay.sock --image IMAGE --out runs/NAME
node transcript.mjs runs/NAME/transcript-L1.jsonl --failures
```

`runs/NAME` holds the prompts, transcripts, sources after each level, every grade and `summary.json`. Run the same command again to continue an interrupted attempt from its last graded level. The runner grades inconclusive suites up to three times and stops without a score if any check stays unmeasured. With `--follow-up FILE` it instead sends that text after the last graded level and grades only the suites that failed there. Copy the run directory first. It differs from the appliance in two ways: grading runs on copies of the app and the agent's home directory, and the coding container keeps ordinary internet access through Docker's bridge.

See the [27 December results](results/README.md) for scores and the Hirsel backlog they produced.

## Integration

[install.mjs](install.mjs) registers a hosted stack using the PostgreSQL adapter as the template, installs the Hirsel Store binary in `Controller.Dockerfile` (`--offline --frozen --approve sha256:417bc0d5...`), copies [reference-app/](reference-app/) paired with the upstream reference client as `ecommerce-reference-hirsel`, and registers [hirsel-ecommerce-mutations.json](hirsel-ecommerce-mutations.json) (162 L3 mutations covering all 113 scored checks / 177 points) in `reference-apps/registry.json` and `tracks/ecommerce/composition/calibrations/dependency-l3.json`. The [agent instructions](hirsel.md) require a native Hirsel server, the supplied `DATABASE_URL` and the usual `/app/start.sh`. The benchmark owns the tests, direct database reads and stock corrections. The upstream feature tasks, browser actions, crash checker and scoring code stay unchanged.

The [database process](store/main.hirsel) runs native Hirsel Directory Store in the attempt's separate backend container. The application and grader reach the same database over authenticated loopback HTTP. Each attempt gets its own anonymous local Docker volume at `/var/lib/hirsel/data`. Writes wait for `store.durable` before success. The volume survives application and database restarts. Upstream teardown removes it with the container.

The HTTP document interface is specific to this benchmark. Each native table holds JSON documents keyed by row number. Reads return a versioned snapshot. Writes replace the named tables' contents in one transaction, subject to a database-wide version check and a 1 MiB request limit. Schema creation is separate, so an interruption can leave an empty new table. This setup measures a hosted deployment with a single writer. It cannot establish performance or crash behavior for an application embedding Store.

For an authorized campaign follow `.upstream/tools/stack-bench/GETTING-STARTED.md` from the generated checkout with `HIRSEL_KIT` exported, archive the full appliance `qualify-reference` and `qualify-null` bundles for `ecommerce` L3 + `ecommerce.progression-catalog`, and verify the Hirsel plan and selected model before starting. Use a dedicated Docker daemon because the appliance shares state across installations. Never put credentials in the kit or checkout. No leaderboard submission is part of setup.
