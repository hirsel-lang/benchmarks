# Package manager and registry server

Reproducible benchmark, stress-test, profiling, and deep conformance suite for
the real Hirsel package manager (`hirsel lock` / `pack` / `publish` / `add` /
`check` / `registry`) and the real [`hirsel-lang/registry`](https://github.com/hirsel-lang/registry)
server (`local_front` HTTPS reverse proxy + `local_writer` transparency-log
writer pinned at `c6637b15ceeb611cc570aba36c0d4065d7f80915`).

Run from `pkg-registry/` on Linux x86-64 with Bash 5, `taskset`, `strace`,
`curl`, `/usr/bin/time`, `python3`, `cargo`, and `hirsel` on `PATH` (override
with `HIRSEL=/path/to/hirsel`):

```bash
make -C pkg-registry build
make -C pkg-registry test
make -C pkg-registry measure ROUNDS=3 SERVER_CPUS=0-3 CLIENT_CPUS=4-7
make -C pkg-registry profile
```

The harness (`main.hirsel`, `fixture.hirsel`, `tar_security.hirsel`,
`resolver_model.hirsel`, `server_bench.hirsel`, `laws.hirsel`) is written in
pure Hirsel with a thin `Makefile` that builds the release harness and the
pinned `front` and `writer` release binaries.

## Deterministic fixture corpus

`target/bench fixture <dir> <N> <packed>` generates 100% offline reproducible
4-tier diamond dependency DAG workspaces for both Hirsel (`hirsel.hdata`
workspace members) and Cargo (`Cargo.toml` workspace members), plus `packed`
deterministic sorted-USTAR `tar+zstd` package archives and a combined corpus
SHA-256 digest:

- Tier 0 (base libraries): `0 .. N/4 - 1` (0 deps)
- Tier 1 (core libs): `N/4 .. N/2 - 1` (2 deps in Tier 0)
- Tier 2 (mid libs): `N/2 .. 3N/4 - 1` (2 deps in Tier 1 + 1 direct diamond dep in Tier 0)
- Tier 3 (feature libs): `3N/4 .. N - 1` (2 deps in Tier 2 + 1 in Tier 1 + 1 in Tier 0)
- Root `app_root`: depends on up to 24 Tier-3 packages, pulling the entire DAG through diamond edges.

| Corpus | Packages | Packed `.tar.zst` | Generation time | Corpus SHA-256 |
|---|---:|---:|---:|---|
| `corpus_50` | 50 | 20 | 15.1 ms | `8992de48cd86d2f24eaf7bbb180173db43c9e30accb21163061b31a0a24ebbcb` |
| `corpus_200` | 200 | 20 | 66.3 ms | `11a2240774bf07ed45efecde51eae4ede5c71ae9c261d5723800996eba45a9f9` |
| `corpus_500` | 500 | 20 | 174.3 ms | `fa74029c90fa2ca47cb099d45a2ff6c0e54a8eb64e18d2556587bd6de8e0d5ef` |

## Measured run

Measured on `turbo2-sam` (`AMD Ryzen 9 5950X 16-Core Processor`, Linux x86-64,
server pinned to CPUs `0-3`, client/load pinned to CPUs `4-7`, `ROUNDS=3`),
`hirsel 0.0.0-dev (ffcb0f045d)`, `cargo 1.99.1 (5f94df478 2026-08-27)`,
`registry` pinned at `c6637b15ceeb611cc570aba36c0d4065d7f80915`. Full raw output
is saved in [results.txt](results.txt) and profiling data in
[profile.txt](profile.txt).

### 1. Client resolve, lock, verify & pack (Hirsel vs Cargo, 3-round medians)

Hirsel and Cargo are interleaved per round on identical 50 / 200 / 500-package
diamond DAG workspaces.

**Apples-to-apples note:** Both `hirsel lock` and `cargo generate-lockfile
--offline` resolve the full offline workspace dependency graph and write a
deterministic lockfile (`hirsel.lock` / `Cargo.lock`). For warm no-op
verification, `hirsel lock --locked --offline` verifies the lockfile in place
with no JSON serialization, whereas Cargo lacks a pure lock-verify subcommand so
`cargo metadata --locked --offline --format-version 1` is the closest standard
equivalent (which also emits resolved graph JSON to `/dev/null`).

| Operation | 50 pkgs (ms) | 200 pkgs (ms) | 500 pkgs (ms) | Peak RSS (500 pkgs) |
|---|---:|---:|---:|---:|
| Cold lock — Hirsel (`hirsel lock`) | **16.37** | **27.58** | **47.07** | 44.6 MB |
| Cold lock — Cargo (`cargo generate-lockfile --offline`) | 72.67 | 113.54 | 295.77 | 32.0 MB |
| **Speedup (Hirsel vs Cargo, cold lock)** | **4.4x** | **4.1x** | **6.3x** | |
| Warm verify — Hirsel (`hirsel lock --locked --offline`) | **19.25** | **30.19** | **34.12** | 44.4 MB |
| Warm verify — Cargo (`cargo metadata --locked --offline`) | 127.10 | 165.95 | 314.94 | 38.9 MB |
| **Speedup (Hirsel vs Cargo, warm verify)** | **6.6x** | **5.5x** | **9.2x** | |
| Package pack — `hirsel pack` (12-file scoped pkg) | 22.85 | 22.87 | 19.72 | 63.4 MB |
| Harness `tar+zstd` pack (`app_root`, sorted USTAR) | 4.98 | 5.92 | 4.41 | 3.9 MB |
| Harness `tar+zstd` verify + hardened unpack | 4.06 | 5.01 | 3.44 | 3.8 MB |

### 2. Live loopback registry: publish, cold fetch, warm re-install

Real `local_front` (HTTPS TLS 1.3) + `local_writer` (in-process simulated S3
object store, signed release + status transparency logs, self-certified scope
enrollment):

| Operation | Median (ms) | Min / Max (ms) | Peak RSS | Notes |
|---|---:|---:|---:|---|
| `hirsel publish` (single scoped pkg, 6 publishes) | **472.2** | 432.5 / 770.3 | — | 1 enroll + 6 publishes = 7 (fits `front` Submit burst=6+1) |
| Cold fetch + verify + lock (`hirsel lock`, 6 published deps) | **413.52** | 412.65 / 438.92 | 61.9 MB | ~69 ms/pkg over loopback HTTPS |
| Warm no-op verify (`hirsel lock --locked --offline`, 6 deps) | **13.12** | 10.51 / 13.44 | 36.8 MB | **31.5x faster** than cold fetch |
| Warm offline compile check (`hirsel check --locked --offline`) | **24.00** | 22.30 / 40.81 | 46.9 MB | Type-checks consumer + 6 cached registry packages |

### 3. Registry server throughput, latency, rate limits & peak RSS (3-round medians)

#### Direct `writer` HTTP (`http://127.0.0.1:<writer_port>`, pooled keep-alive)

`writer` defaults to `registry_policy.DEFAULT_HTTP_SLOTS = 12` concurrent
connection slots (`conns_max = http_max = sockets_max = streams_max = 12`).
At `w=1` and `w=8`, error rate is **0% (`s5xx=0`)** across every workload. At
`w=16` (`> 12` slots), excess workers overflow `conns_max`, stall in the 20 ms
admission window, and receive **HTTP 503** (`p99` jumps cleanly to `~20.6 ms`).

| Workload | Workers | QPS | p50 (us) | p95 (us) | p99 (us) | 5xx / 1600 |
|---|---:|---:|---:|---:|---:|---:|
| `GET /log/checkpoint` | 1 | 2,978 | 338 | 398 | 441 | 0 |
| `GET /log/checkpoint` | 8 | **3,790** | 2,087 | 2,557 | 2,910 | 0 |
| `GET /log/checkpoint` | 16 | 3,716 | 2,987 | 5,398 | 20,569 | 64 |
| `GET /status/checkpoint` | 1 | 3,100 | 332 | 378 | 425 | 0 |
| `GET /status/checkpoint` | 8 | **3,894** | 2,027 | 2,511 | 2,684 | 0 |
| `GET /log/tile/entries/000.p/7` (~54 KB) | 1 | 2,801 | 347 | 437 | 509 | 0 |
| `GET /log/tile/entries/000.p/7` (~54 KB) | 8 | **3,152** | 2,473 | 3,068 | 3,177 | 0 |
| `GET /c/<root>.zst` (archive 200, 4.9 KB) | 1 | 1,420 | 661 | 881 | 1,261 | 0 |
| `GET /c/<root>.zst` (archive 200, 4.9 KB) | 8 | **1,761** | 4,429 | 5,604 | 5,955 | 0 |
| `GET /log/checkpoint` (`If-None-Match` 304) | 8 | **4,079** | 1,909 | 2,299 | 2,652 | 0 |
| `GET /c/<root>.zst` (`If-None-Match` 304) | 8 | **1,833** | 4,161 | 5,479 | 6,084 | 0 |
| `GET /c/<missing>.zst` (404) | 8 | **1,518** | 5,076 | 6,532 | 7,030 | 0 |
| `GET /log/pending/0` (private prefix deny) | 8 | **24,300** | 305 | 427 | 624 | 0 |
| Mixed (60% 200 / 25% 304 / 15% 404) | 8 | **2,467** | 3,345 | 4,600 | 4,936 | 0 |
| Mixed (60% 200 / 25% 304 / 15% 404) | 16 | 2,484 | 4,731 | 20,361 | 20,584 | 100 |

Peak server RSS across the full 3-round read sweep: **`front` 7.2 MB (`7,416 KB`)**,
**`writer` 88.4 MB (`90,528 KB`)**.

#### Reverse proxy `front` HTTPS TLS 1.3 (`https://127.0.0.1:<front_port>`)

`front_admission.hirsel` enforces a hard-coded per-IP `Writer` GET bucket
(`burst = 40`, `interval = 50 ms` = 20 req/s steady state):

| Workload | Workers | Total reqs | QPS | p50 (us) | p99 (us) | 200 / 304 / 404 | 429 |
|---|---:|---:|---:|---:|---:|---:|---:|
| `GET /log/checkpoint` | 1 | 30 | 1,647 | 591 | 702 | 30 | 0 |
| `GET /c/<root>.zst` (archive 200) | 4 | 32 | 1,298 | 2,394 | 7,414 | 32 | 0 |
| `GET /log/checkpoint` (ETag 304) | 4 | 32 | 1,863 | 1,372 | 5,647 | 32 | 0 |
| `GET /c/<missing>.zst` (404) | 4 | 32 | 977 | 3,647 | 5,875 | 32 | 0 |
| Burst-80 rate-limit probe (`/log/checkpoint`) | 8 | 80 | 3,388 | 230 | 10,240 | 40 | **40** |

### 4. Publish / admission under sustained concurrent read contention

8 concurrent reader workers continuously fetch `/log/checkpoint` and verify the
C2SP Ed25519 checkpoint signature + tree-size monotonicity while 6 live
packages are published sequentially through `front` -> `writer`:

| Metric | Measured value |
|---|---|
| Verified concurrent reads (7.0 s window) | **26,342** (`3,762 QPS`) |
| Reader latency (p50 / p95 / p99) | `1,923 us` / `2,605 us` / `3,156 us` |
| Live publish latency under read load (6 pkgs) | **449.4 ms** median (`444.2–460.4 ms`) |
| Tree-size monotonicity & Ed25519 signature check | `tree_min=1 -> tree_max=7`, `monotonic_ok=true`, `sig_ok=true` |
| Dropped publishes / 429 / 5xx / transport errors | **0 / 0 / 0 / 0** |
| Peak server RSS under mixed publish + read load | **`front` 6.0 MB (`6,140 KB`), `writer` 29.8 MB (`30,488 KB`)** |

## Profiling & syscall diagnostics (`make profile`)

Full outputs are saved in [profile.txt](profile.txt):

- **Per-phase pure-Hirsel archive/hash/unpack (`phase-profile`, 25 rounds on `app_root`, 896-byte `.tar.zst`):**
  `avg_pack_us=115 us`, `avg_sha256_us=<1 us`, `avg_verify_unpack_us=93 us`.
- **`hirsel prof exec --mem=sampled` on `target/bench fixture 500 20`:**
  124.4 ms wall, 139 CPU samples, 9.3 MB sampled allocations (`1.13 MB` peak live retained); top allocator sites are `std/zstd_encode/zero_bytes` (`4.57 MB` across 56 arena calls) and `fixture/generate_corpus` string/list builders.
- **`strace -f -c` on 500-pkg `hirsel lock` (cold vs warm `--locked --offline`):**
  - Cold lock: **6,163 syscalls** (`2,030 openat2`, `1,527 fstat`, `1,514 close`, `1,007 read`, `1 fdatasync`, `1 renameat2`) — 33.4 ms in kernel.
  - Warm verify `--locked --offline`: **6,151 syscalls** (`2,025 openat2`, `1,529 fstat`, `1,512 close`, `1,009 read`), `45.4 MB` peak RSS, `0` major / `2,036` minor page faults.
- **`strace -f -c` on live HTTPS client operations:**
  - Single `hirsel publish`: **781 syscalls**, **`8 socket` + `8 connect`** calls (full TCP + TLS 1.3 teardown/rebuild per HTTP request).
  - Cold `hirsel lock` (3 published deps): **694 syscalls**, **`6 socket` + `6 connect`** calls (2 new TCP + TLS 1.3 handshakes per dependency) plus **`5 fdatasync` + `8 fsync`** (13 syncs for 3 packages).
- **`hirsel prof attach` on live `writer` under 8-worker `/log/checkpoint` load (3.0 s, 2,791 samples, 84.8% DWARF-attributable):**
  - `std/http/handle_in_child` + `std/http/handle` (`348.5 ms` inclusive, 11.6%) + `acquire_pages` (68 samples)
  - `hirsel.ai/aws_sigv4@1/aws_sigv4/verification_input` (`154.1 ms`, 5.1%) + `hirsel_core_sha256_blocks` (55 samples)
  - `task_channel_receive` in `hirsel.ai/s3@2/s3/receive_ticket` (`134.1 ms`, 4.5%)
  - `hirsel.ai/s3@2/s3/connect_pool` (`121.3 ms`, 4.0%) -> `std/http_client/connect_socket` (`36.1 ms`) + `std/http_client/close` (`17.1 ms`)
  - `live_secret_derive_hmac_sha256` in `hirsel.ai/s3@2/signing_keys/derive_key` (`119.2 ms`, 4.0%)
  - `hirsel.ai/s3@2/sim_wire/parse_headers` (`75.0 ms`, 2.5%)

## Correctness, security & concurrency test suite (`make test`)

`make test` runs three verification tiers and exits non-zero on any failure:

1. **Pure-Hirsel `@test` laws (`hirsel test . --all --locked` — 9/9 passing):**
   - `deterministic_fixture_corpus_and_acyclic_dag`: identical SHA-256 across independent runs, topological DAG acyclicity.
   - `semver_prerelease_and_boundary_precedence`: SemVer 2.0 numeric vs alphanumeric precedence, pre-release isolation (`1.2.3-alpha < 1.2.3`), caret/tilde/zero-major (`^0.2.3`, `^0.0.3`, `~1.2.3`) boundaries.
   - `diamond_backtracking_and_conflict_diagnostics`: multi-version diamond convergence via backtracking (`A -> B ^1.0, C ^1.0; B@1.1 -> D ^2.0; C@1.0 -> D ^1.0` backtracks `B` to `1.0.0`) plus unsatisfiable conflict diagnostics.
   - `cyclic_dependency_rejection`: 2-node and 3-node cycle detection.
   - `lockfile_determinism_under_reordering`: byte-identical lock resolution regardless of manifest dependency order.
   - `retired_yanked_taken_down_and_cooldown_policy`: retired (yanked) refusal for fresh resolves while permitting already-locked versions, hard takedown refusal even when locked, and publish cooldown window enforcement.
   - `tampered_archive_and_path_traversal_refusal`: 1-bit tampered `.tar.zst` SHA-256 rejection; hostile USTAR archives with `../escape`, `/etc/passwd`, nested `a/../../escape`, `C:\evil`, symlinks (`typeflag='2'`), and hardlinks (`typeflag='1'`) rejected with zero files written outside target root.
   - `ed25519_checkpoint_signature_verification`: real RFC 8032 / C2SP note verification using `core.ed25519.verify` — valid note passes, 1-bit tampered body, 1-bit tampered signature, wrong key hash, and wrong public key all rejected.
   - `etag_if_none_match_semantics`: strong ETag, weak `W/` ETag, multi-value lists, wildcard `*`, and non-matching ETag rules (RFC 9110).
2. **Real `hirsel` CLI edge-case tests:**
   - Diamond workspace `hirsel lock` + `hirsel check` pass.
   - Lockfile determinism (`cmp` byte-identical `hirsel.lock` under reversed dependency order).
   - 2-node (`local/cyc2_a@1`) and 3-node (`local/cyc3_a@1`) cycle rejection.
   - Conflicting major-version member path rejection (`local/conf_d@2`).
   - 1-bit tampered `.tar.zst` SHA-256 rejection.
3. **Live real `registry-front` + `writer` integration, security & concurrency tests:**
   - Self-certified scope enrollment + live package publish.
   - Live HTTP semantics on both `front` (HTTPS) and `writer` (HTTP): valid Ed25519 checkpoint + tampered-signature rejection, strong & weak `If-None-Match` -> `304`, non-matching ETag -> `200`, archive SHA-256 verification, missing archive -> `404`, private prefix `/l/` & `/log/pending/0` denied (`403` on `front`, `404` on `writer`), `DELETE` -> `405`.
   - Identical re-publish idempotency (tree size unchanged), duplicate version publish with different content rejected (`409`), unauthorized key publish rejected (`403`).
   - Live consumer fetch + offline `hirsel check`, followed by flipping 1 bit in the cached `--package-store` archive blob -> real `hirsel check --frozen` rejects it (`is damaged in the package store`, exit 2).
   - Live `hirsel registry retire --reason deprecated` -> fresh `hirsel add` refused (`no eligible release`) -> `hirsel registry reinstate`.
   - 8-worker concurrent `publish-stress-reader` (16,846 Ed25519-verified reads at 3,742 QPS) during 5 live publishes: `tree_size 1 -> 6`, `0` dropped publishes, `monotonic_ok=true`, `sig_ok=true`.

## Bottlenecks & upstream findings

Every finding below is backed directly by measurements in `results.txt`,
`profile.txt`, and source inspection of `hirsellang` and
`hirsel-lang/registry` (`c6637b15ceeb611cc570aba36c0d4065d7f80915`):

1. **Client creates a fresh TCP + TLS 1.3 connection pool per HTTP request (`hirsel-cli-args/pkg_transport.hirsel:92-103`):**
   - `request()` builds and tears down `registry_pool` (CA PEM parse + pool spawn + TCP connect + TLS 1.3 handshake) on every single HTTP call.
   - `strace -f -c` proves `8 socket`/`8 connect` for one `hirsel publish` and `6 socket`/`6 connect` (plus `13 fsync/fdatasync`) for a 3-package cold `hirsel lock` (`413.5 ms` for 6 loopback packages = `~69 ms/pkg`).
   - **Fix:** Hoist a persistent `http_client.Pool` per command invocation so TLS 1.3 + HTTP/1.1 keep-alive connections are reused across checkpoint, tile, status, and archive fetches.
2. **Every `writer` `GET /log/checkpoint` performs a full S3 HTTP round-trip + SigV4 key derivation (`hirsel-lang/registry` `static.hirsel:575-625`, `hirsel.ai/s3@2/signing_keys.hirsel:9`):**
   - `hirsel prof attach` on live `writer` shows `aws_sigv4/verification_input` (5.1% CPU), `s3/receive_ticket` (4.5%), `s3/connect_pool` (4.0%), `s3/signing_keys/derive_key` (4.0% — 4 chained HMAC-SHA256 calls per request!), and `sim_wire/parse_headers` (2.5%) dominating read CPU.
   - Because private prefix rejection (`/log/pending/0`) bypasses `front.tx` and S3, it runs at **24,300 QPS** (`p50 = 305 us`) vs **3,790 QPS** (`p50 = 2,087 us`) for `/log/checkpoint` (**6.4x slower**).
   - **Fix:** Cache the latest committed release/status checkpoints and immutable tiles/archives in memory in `writer` (invalidated atomically on commit), and cache the daily AWS SigV4 signing key per `(date, region, service)` in `hirsel.ai/s3@2`.
3. **Archive `If-None-Match` 304 still pays full S3 stream open + status sync (`static.hirsel:575-625`), and 404 is slower than 200:**
   - `GET /c/<root>.zst` with matching `If-None-Match` returns `304` (0 body bytes) at **1,833 QPS / p50 4,161 us**, almost identical to a full `200` download (**1,761 QPS / p50 4,429 us**), because `static.hirsel` runs `commit.sync_status` and opens the S3 object stream before checking the ETag and discarding the stream.
   - Missing archive `404` runs at **1,518 QPS / p50 5,076 us** (14% *slower* than a `200` hit) because it executes both `commit.sync_status` and `commit.sync_release` serially before returning `404`.
   - **Fix:** Check `If-None-Match` against the content-addressed root digest (or cached metadata) before opening S3, and coalesce/cache status+release log heads.
4. **Low default `writer` HTTP slot cap causes 503 overload cliff above 12 concurrent connections (`core/programs/registry_policy/policy-schema.hirsel:196`):**
   - `DEFAULT_HTTP_SLOTS = 12` caps `conns_max = http_max = sockets_max = streams_max = 12`. At 8 workers, `writer` serves 0% 5xx; at 16 workers, 4–10% of requests stall for 20 ms and return HTTP `503` (`p99 = 20.6 ms`).
   - **Fix:** Raise `DEFAULT_HTTP_SLOTS` (or separate cheap read-handler memory budgets from large upload/frame streams) so modest concurrent traffic doesn't shed load at 13 connections.
5. **Hard-coded per-IP `front` rate limits without local/CI override (`front_admission.hirsel:55-82`):**
   - `Submit` is fixed at `burst = 6`, `interval = 10 s` (8th rapid publish/admin call from one IP returns HTTP `429`), and `Writer` GETs are fixed at `burst = 40`, `interval = 50 ms` (verified by our burst-80 probe: exact 40×`200` + 40×`429`). A monorepo publishing >6 workspace packages or a cold client fetching >40 tiles/archives directly from origin hits `429` immediately.
   - **Fix:** Make rate-limit parameters configurable in `front` deploy config (and relax/disable them in `local_front`).
6. **Warm `hirsel lock --locked --offline` performs 99.8% of cold-lock syscalls:**
   - `strace -f -c` on 500 packages shows `6,151` syscalls (`2,025 openat2`, `1,529 fstat`, `1,512 close`, `1,009 read`) for `--locked --offline` vs `6,163` syscalls for a cold lock — ~4 opens and ~3 stats per package with no stat/mtime fast-path.
   - **Fix:** Reuse open directory handles and compare manifest/lock mtimes+sizes before re-parsing all manifests when verifying an unchanged lockfile.
7. **Quadratic client resolver & linear history scans (`hirsel-cli-args/pkg_upgrade.hirsel:160-315`, `pkg_registry.hirsel:550-592`):**
   - `upgrade_mixed` replays prior decision steps on each added package (`O(N^2 * E)` even without conflicts), and `eligible_indices` / `replay_heads` linearly scan + insertion-sort all `history.releases` and re-decode JSON on log refreshes.
8. **Upstream `hirsel-lang/registry` (`c6637b1`) manifest pin drift:**
   - Pins older `hirsel.ai/s3@2` (`sha256:96e98f3e...` vs current toolchain `sha256:46e0c32c...`) and `hirsel.ai/mcp@2` (`59e57875`, broken by `std.json.SchemaWriteError` rename, fixed in `ef703c24`). `Makefile` patches these cleanly in `target/upstream` before building `--frozen`.
