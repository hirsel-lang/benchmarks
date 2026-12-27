# Cold Deployment Qualification (§5)

Independent qualification harness and fail-closed receipt validator for cold deployment of the packed Actor and Hub (sections 5–6).

## Acceptance Gates

1. **Full deploy-to-ready clock `<= 45.000 s`:**
   - Monotonic timer starts immediately before invoking `hirsel deploy` and stops on the first successful HTTP `GET /hirsel/status` reporting the new Hub generation `ready`, confirmed against a matching deployment receipt and zero deferred compilation after ready.
   - Includes local checks, transfer, admission, compilation, linking, Describe, publication, scripted immediate approvals, and startup, with zero approval round-trip deductions.
   - Approval-only intervals (`first_approval_s`, `decision_to_ready_s`, per-member intervals) are recorded as **diagnostic fields only**; approval-only pass criteria are retired.

2. **Single aggregate `2 GiB` cgroup v2 parent:**
   - All participants (CLI, compiler services, host, launcher, children, inspector, serving processes) execute inside one fresh cgroup v2 parent with `memory.max=2147483648` (`2 GiB`) and `memory.swap.max=0`.
   - Ancestry and effective limits are verified before any participant does work via `cgroup.py _exec`.
   - Aggregate `memory.peak` and `memory.events` deltas are captured through smoke. Escaping PIDs/scopes, OOM/kill events, missing evidence, and max-of-individual-peaks substitutes fail closed.

3. **Cold start controls:**
   - Application build, native, part, compiler service, and assembly caches are cleared and confirmed empty (`0` files) before `hirsel deploy`.
   - Recipe construction runs in an isolated cache and temp directory outside the deployment cache.
   - The installed release kit and published recipe code-store are scanned to confirm zero app-specific native objects (`HIRMOD` binaries or app-specific native objects).
   - Host deployment state starts empty; OS page-cache conditions (`/proc/meminfo`, `loadavg`, PSI) are recorded; preflight before timing, remote cache hits, warmed compiler workers, and side-loaded artifacts fail closed.

4. **Proof of service (smoke):**
   - Immediately executes two HTTP `POST /actor` calls (`Host: hub.churn.test`, `x-actor-key: smoke-actor-1`):
     1. HTTP `200` with JSON `status == "created"` and nonempty `base`.
     2. HTTP `200` with JSON `status == "exists"` and identical nonempty `base`.
   - Reports first-use latency and verifies both installed `HIRMOD` module identities (Actor + Hub) against the built recipe and compiler pins plus positive application work.

5. **Machine-readable receipt & host lease:**
   - Emits one `hirsel-cold-deploy/receipt/1` JSON per run containing monotonic marks, per-phase work counters, hit provenance, assembly identities, activation, both smoke responses, cgroup evidence, exit status, source-to-ready (including recipe build), isolated receiver time, install time, kit size, and exact fixture/lock/toolchain/source pins (`b13b762726a22a54d8c83277798ce016af257f6a` baseline).
   - Integrates with `the host measurement guide`: reference host Ryzen 9 5950X, shielded CPUs `16-17`, `HIRSEL_JOBS=2`, `flock -x /tmp/hirsel-ccd0.lock` (or bazelbox drain with guaranteed executor restoration on all exits).

## Entrypoints

```sh
# Execute a cold-deploy qualification run
python3 cold-deploy/harness.py run \
  --hirsel /path/to/toolchain/hirsel \
  --workload /path/to/g33-workload \
  --out /path/to/run-out \
  --source-commit <40-hex-sha> \
  --install-seconds <seconds> \
  --measure-isolated-receiver

# Validate a receipt fail-closed
make -f tools/Makefile build
target/judge validate < /path/to/run-out/receipt.json --require-reference-machine

# Compare paired baseline vs candidate receipts (a mean cannot hide a missed deadline)
python3 cold-deploy/harness.py compare --base base-*.json --cand cand-*.json
```

## Portable run

`workload.json` runs one deployment through Hirsel's portable runner, for tracking startup between releases. It is not a qualification run.

```sh
bash hirsel-perf/run --workload /ABSOLUTE/PATH/hirsel-benchmarks/cold-deploy
```

`portable.py` deploys the `actor-churn` application to a host with an empty deployment directory (`hirsel`) and restarts an already deployed host (`warm-restart`). Both report the time to ready, the first request, and the group's counters and peak memory. A run passes when both serve the same application and the actor created by the first call is found by the second. Each run starts with an empty local compile cache, but the 2 GiB limit, the CPU shield and the check for remote cache hits are absent, so the gates above do not apply to these figures.

`harness.py` still calls the deployment interface that Hirsel has since removed, so a qualification run needs that driver ported first.
