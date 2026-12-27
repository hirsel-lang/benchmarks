# Step 1 summary — gemini-neon data-structure benchmark mirror

Generated during initial repository setup. Repository root: `data-structures`.

## Verdict

- **Downloaded cleanly:** 198 upstream files: all 9 `PROMPT.md` files, all 45 benchmark-owned language drivers, all 45 language `BINDING.md` files, all 45 `generation.log` files, and all 54 C/C++/Rust/Zig/Go solution source files for `gemini-4-neon_high`.
- **Build status on this Linux x86-64 host:** 45/45 peer solutions compile.
- **Correctness status:** 45/45 peer drivers complete the reconstructed correctness matrix with zero driver failures, expected 140/150 check lines per peer, and **identical `(ops, checksum, verify)` fingerprints across all five languages for every benchmark/case/size**.
- **Important caveat:** the upstream `run-tests` helper and Go `go.mod` are not publicly fetchable. The local correctness result is therefore not a byte-for-byte execution of the hidden upstream runner; it is a strict driver-self-check plus five-way cross-language differential using the documented case set and matching published check counts. Since every downloaded solution already passed the official upstream runner on macOS, this is strong evidence of Linux correctness and portability.
- **Step 2 readiness:** ready. The exact driver interfaces are present for all five peers, the Hirsel toolchain is already built locally, and index-pool/flat-array representations are either explicitly allowed or demonstrated by accepted upstream solutions. `radix` and variable-height `skiplist` are the two representation-heavy ports; `unionfind`, `heap`, `hashmap`, and `dlist` are the easiest first ports.

## Repository contents and reproducibility

- `tools/download_upstream.py` — downloader/prober; records every URL and HTTP status in `upstream-manifest.json`.
- `tools/linux-cc` and `tools/linux-cxx` — clean Linux compiler wrappers. They translate the macOS-oriented `-mcpu=native` to `-march=native` without editing upstream sources. The C++ wrapper also adds `-fsized-deallocation`, needed because Linux clang does not enable the standard sized-deallocation declarations used by `unionfind.hpp` by default.
- `tools/build_peers.py` — copies upstream drivers/solutions into ignored `build/` directories and compiles them. No upstream source file is modified.
- `tools/test_peers.py` — runs the reconstructed correctness matrix and compares fingerprints across languages.
- `.toolchains/` and `build/` are intentionally ignored because they are large local artifacts. `test-results/` is small and is kept as evidence.

## Local toolchain inventory

| component | host state | version / location | use in verification |
|---|---|---|---|
| C compiler | installed | `Ubuntu clang version 18.1.3 (1ubuntu1)`; also `gcc (Ubuntu 13.3.0-6ubuntu2~24.04.1) 13.3.0` | clang 18 through `tools/linux-cc`; 9/9 build |
| C++ compiler | installed | `Ubuntu clang version 18.1.3 (1ubuntu1)`; also `g++ (Ubuntu 13.3.0-6ubuntu2~24.04.1) 13.3.0` | clang++ 18 through `tools/linux-cxx`; 9/9 build after `-fsized-deallocation` wrapper fix |
| Rust | installed | `rustc 1.99.1 (58cf8f9c3 2026-10-13)`, `cargo 1.99.1 (5f94df478 2026-08-27)` | direct `rustc` build, no Cargo; 9/9 build |
| Zig | installed | system `0.16.0` at `zig on PATH` | 9/9 compile and 9/9 reconstructed correctness pass with system Zig 0.16.0 |
| Zig exact upstream | not preinstalled | downloaded portable `0.17.1` to ignored `.toolchains/zig/` | primary build because upstream reported zig 0.17.1; 9/9 build+pass |
| Go | **not preinstalled** (`go` absent from PATH and common install locations) | downloaded portable `go version go1.27.4 linux/amd64` to ignored `.toolchains/go/`; this exactly matches the upstream reported Go version | 9/9 build+pass |
| Hirsel | no `hirsel` on PATH; no rebuild triggered | prebuilt `hirsel on PATH`; `hirsel 0.1.0`, `compiler 642ce3537aec56660582f30ea377d4e9a80d2881e8b4a29b17e3639b2ab14836` | located only; Step 2 can use it directly |

The prebuilt Hirsel toolchain bundle also contains `bin/ld.lld`, `lib/libLLVM.so.23.1`, target runtime archives, and core packages. The newer of the two local bundles was built at 2026-11-24 17:25 local time; the other was built at 16:09. No Hirsel compilation was started.

## Linux portability fixes

No upstream source file was edited. Three toolchain-level issues were handled outside the sources:

1. `-mcpu=native` is accepted by Apple clang but rejected by Linux x86-64 clang. The wrappers translate it to `-march=native`.
2. `unionfind/solutions/.../cpp/unionfind.hpp` explicitly calls the standard sized+aligned `::operator delete(void*, size_t, align_val_t)`. Linux clang does not declare it unless sized deallocation is enabled, so `tools/linux-cxx` adds `-fsized-deallocation`. After that, all C++ solutions compile with clang++; no source workaround was needed.
3. Go was absent on the host. The exact upstream Go version, 1.27.4, was downloaded into the repo-local ignored `.toolchains/` directory. The upstream `go.mod` file itself is not public, so the build harness generates the minimal documented module file (`module bench`) in the ignored build directory.

## Build and correctness matrix

| benchmark | C | C++ | Rust | Zig | Go | cross-language fingerprints |
|---|---|---|---|---|---|---|
| `btree` | build PASS; 150/150 PASS | build PASS; 150/150 PASS | build PASS; 150/150 PASS | build PASS; 150/150 PASS | build PASS; 150/150 PASS | match |
| `dlist` | build PASS; 140/140 PASS | build PASS; 140/140 PASS | build PASS; 140/140 PASS | build PASS; 140/140 PASS | build PASS; 140/140 PASS | match |
| `hashmap` | build PASS; 150/150 PASS | build PASS; 150/150 PASS | build PASS; 150/150 PASS | build PASS; 150/150 PASS | build PASS; 150/150 PASS | match |
| `heap` | build PASS; 150/150 PASS | build PASS; 150/150 PASS | build PASS; 150/150 PASS | build PASS; 150/150 PASS | build PASS; 150/150 PASS | match |
| `radix` | build PASS; 150/150 PASS | build PASS; 150/150 PASS | build PASS; 150/150 PASS | build PASS; 150/150 PASS | build PASS; 150/150 PASS | match |
| `rbtree` | build PASS; 150/150 PASS | build PASS; 150/150 PASS | build PASS; 150/150 PASS | build PASS; 150/150 PASS | build PASS; 150/150 PASS | match |
| `rtree` | build PASS; 140/140 PASS | build PASS; 140/140 PASS | build PASS; 140/140 PASS | build PASS; 140/140 PASS | build PASS; 140/140 PASS | match |
| `skiplist` | build PASS; 150/150 PASS | build PASS; 150/150 PASS | build PASS; 150/150 PASS | build PASS; 150/150 PASS | build PASS; 150/150 PASS | match |
| `unionfind` | build PASS; 140/140 PASS | build PASS; 140/140 PASS | build PASS; 140/140 PASS | build PASS; 140/140 PASS | build PASS; 140/140 PASS | match |

Upstream generation logs already reported these official passes on the benchmark author's macOS/arm64 machine:

| benchmark | C | C++ | Rust | Zig | Go |
|---|---|---|---|---|---|
| `btree` | 150 checks/0.49s | 150 checks/0.84s | 150 checks/0.63s | 150 checks/5.76s | 150 checks/0.52s |
| `dlist` | 140 checks/0.38s | 140 checks/0.71s | 140 checks/0.41s | 140 checks/5.27s | 140 checks/0.45s |
| `hashmap` | 150 checks/0.43s | 150 checks/0.78s | 150 checks/0.5s | 150 checks/5.35s | 150 checks/0.58s |
| `heap` | 150 checks/0.38s | 150 checks/0.87s | 150 checks/0.52s | 150 checks/5.25s | 150 checks/0.51s |
| `radix` | 150 checks/0.96s | 150 checks/1.98s | 150 checks/0.98s | 150 checks/7.53s | 150 checks/0.67s |
| `rbtree` | 150 checks/0.61s | 150 checks/0.96s | 150 checks/0.84s | 150 checks/5.58s | 150 checks/0.8s |
| `rtree` | 140 checks/0.73s | 140 checks/1.17s | 140 checks/0.89s | 140 checks/6.62s | 140 checks/0.45s |
| `skiplist` | 150 checks/0.61s | 150 checks/1.24s | 150 checks/0.71s | 150 checks/5.76s | 150 checks/0.64s |
| `unionfind` | 140 checks/0.49s | 140 checks/0.92s | 140 checks/0.61s | 140 checks/5.73s | 140 checks/0.56s |

### Reconstructed correctness matrix

The hidden helper reports 150 checks for `btree`, `hashmap`, `heap`, `radix`, `rbtree`, and `skiplist`, and 140 for `dlist`, `rtree`, and `unionfind`. Since every driver has 10 cases, these are 15 or 14 case/size checks. The exact upstream size list is not public. The local reconstruction uses edge-heavy logarithmic progressions ending at the documented correctness caps:

- `btree`: `[1, 2, 3, 4, 5, 10, 16, 17, 31, 32, 33, 100, 1000, 10000, 100000]`
- `dlist`: `[1, 2, 3, 4, 5, 10, 16, 17, 31, 32, 100, 1000, 10000, 100000]`
- `hashmap`: `[1, 2, 3, 4, 5, 10, 16, 17, 31, 32, 33, 100, 1000, 10000, 100000]`
- `heap`: `[1, 2, 3, 4, 5, 10, 16, 17, 31, 32, 33, 100, 1000, 10000, 100000]`
- `radix`: `[1, 2, 3, 4, 5, 10, 16, 17, 31, 32, 33, 100, 1000, 10000, 100000]`
- `rbtree`: `[1, 2, 3, 4, 5, 10, 16, 17, 31, 32, 33, 100, 1000, 10000, 100000]`
- `rtree`: `[1, 2, 3, 4, 5, 10, 16, 17, 31, 32, 33, 100, 1000, 10000]`
- `skiplist`: `[1, 2, 3, 4, 5, 10, 16, 17, 31, 32, 33, 100, 1000, 10000, 50000]`
- `unionfind`: `[1, 2, 3, 4, 5, 10, 16, 17, 31, 32, 100, 1000, 10000, 100000]`

For every output line, the driver itself validates structure-specific invariants during untimed verification, and the harness compares `ops`, `checksum`, and `verify` across all five independent implementations. Every one of the 6,600 local checks matched across all languages. Raw output is under `test-results/raw/`; summary JSON is `test-results/correctness-results.json`.

## Missing or unfetchable upstream harness files

The static site exposes files by exact path but no browsable directory listing. `https://ben-chmarks.com/benchmarks/btree/lang/` was tried and returned 404; therefore filenames were recovered from generation logs and predictable binding paths.

Semantically sufficient substitutions:

- `$WORK/SPEC.md` in the generation logs is byte-identical in size and line count to the public `PROMPT.md` (`btree`: 4,691 bytes/91 lines in both), so the spec content is not missing.
- `$WORK/BINDING.md` corresponds to the public per-language `lang/<lang>/BINDING.md`, all of which downloaded.

Truly missing/unfetchable files relevant to the harness:

1. `run-tests` — read by several generation agents as `$WORK/run-tests` (5 lines/244 bytes in the btree Go and Zig logs), but no public copy exists. Exact URLs tried, all HTTP 404:

   - `https://ben-chmarks.com/benchmarks/btree/lang/c/run-tests`
   - `https://ben-chmarks.com/benchmarks/btree/lang/cpp/run-tests`
   - `https://ben-chmarks.com/benchmarks/btree/lang/go/run-tests`
   - `https://ben-chmarks.com/benchmarks/btree/lang/rust/run-tests`
   - `https://ben-chmarks.com/benchmarks/btree/lang/zig/run-tests`
   - `https://ben-chmarks.com/benchmarks/btree/run-tests`
   - `https://ben-chmarks.com/benchmarks/dlist/lang/c/run-tests`
   - `https://ben-chmarks.com/benchmarks/dlist/lang/cpp/run-tests`
   - `https://ben-chmarks.com/benchmarks/dlist/lang/go/run-tests`
   - `https://ben-chmarks.com/benchmarks/dlist/lang/rust/run-tests`
   - `https://ben-chmarks.com/benchmarks/dlist/lang/zig/run-tests`
   - `https://ben-chmarks.com/benchmarks/dlist/run-tests`
   - `https://ben-chmarks.com/benchmarks/hashmap/lang/c/run-tests`
   - `https://ben-chmarks.com/benchmarks/hashmap/lang/cpp/run-tests`
   - `https://ben-chmarks.com/benchmarks/hashmap/lang/go/run-tests`
   - `https://ben-chmarks.com/benchmarks/hashmap/lang/rust/run-tests`
   - `https://ben-chmarks.com/benchmarks/hashmap/lang/zig/run-tests`
   - `https://ben-chmarks.com/benchmarks/hashmap/run-tests`
   - `https://ben-chmarks.com/benchmarks/heap/lang/c/run-tests`
   - `https://ben-chmarks.com/benchmarks/heap/lang/cpp/run-tests`
   - `https://ben-chmarks.com/benchmarks/heap/lang/go/run-tests`
   - `https://ben-chmarks.com/benchmarks/heap/lang/rust/run-tests`
   - `https://ben-chmarks.com/benchmarks/heap/lang/zig/run-tests`
   - `https://ben-chmarks.com/benchmarks/heap/run-tests`
   - `https://ben-chmarks.com/benchmarks/radix/lang/c/run-tests`
   - `https://ben-chmarks.com/benchmarks/radix/lang/cpp/run-tests`
   - `https://ben-chmarks.com/benchmarks/radix/lang/go/run-tests`
   - `https://ben-chmarks.com/benchmarks/radix/lang/rust/run-tests`
   - `https://ben-chmarks.com/benchmarks/radix/lang/zig/run-tests`
   - `https://ben-chmarks.com/benchmarks/radix/run-tests`
   - `https://ben-chmarks.com/benchmarks/rbtree/lang/c/run-tests`
   - `https://ben-chmarks.com/benchmarks/rbtree/lang/cpp/run-tests`
   - `https://ben-chmarks.com/benchmarks/rbtree/lang/go/run-tests`
   - `https://ben-chmarks.com/benchmarks/rbtree/lang/rust/run-tests`
   - `https://ben-chmarks.com/benchmarks/rbtree/lang/zig/run-tests`
   - `https://ben-chmarks.com/benchmarks/rbtree/run-tests`
   - `https://ben-chmarks.com/benchmarks/rtree/lang/c/run-tests`
   - `https://ben-chmarks.com/benchmarks/rtree/lang/cpp/run-tests`
   - `https://ben-chmarks.com/benchmarks/rtree/lang/go/run-tests`
   - `https://ben-chmarks.com/benchmarks/rtree/lang/rust/run-tests`
   - `https://ben-chmarks.com/benchmarks/rtree/lang/zig/run-tests`
   - `https://ben-chmarks.com/benchmarks/rtree/run-tests`
   - `https://ben-chmarks.com/benchmarks/skiplist/lang/c/run-tests`
   - `https://ben-chmarks.com/benchmarks/skiplist/lang/cpp/run-tests`
   - `https://ben-chmarks.com/benchmarks/skiplist/lang/go/run-tests`
   - `https://ben-chmarks.com/benchmarks/skiplist/lang/rust/run-tests`
   - `https://ben-chmarks.com/benchmarks/skiplist/lang/zig/run-tests`
   - `https://ben-chmarks.com/benchmarks/skiplist/run-tests`
   - `https://ben-chmarks.com/benchmarks/unionfind/lang/c/run-tests`
   - `https://ben-chmarks.com/benchmarks/unionfind/lang/cpp/run-tests`
   - `https://ben-chmarks.com/benchmarks/unionfind/lang/go/run-tests`
   - `https://ben-chmarks.com/benchmarks/unionfind/lang/rust/run-tests`
   - `https://ben-chmarks.com/benchmarks/unionfind/lang/zig/run-tests`
   - `https://ben-chmarks.com/benchmarks/unionfind/run-tests`

2. Go module file — every Go binding says solution files are placed next to the driver's `go.mod`, but the file is not public. Exact URLs tried, all HTTP 404:

   - `https://ben-chmarks.com/benchmarks/btree/lang/go/go.mod`
   - `https://ben-chmarks.com/benchmarks/dlist/lang/go/go.mod`
   - `https://ben-chmarks.com/benchmarks/hashmap/lang/go/go.mod`
   - `https://ben-chmarks.com/benchmarks/heap/lang/go/go.mod`
   - `https://ben-chmarks.com/benchmarks/radix/lang/go/go.mod`
   - `https://ben-chmarks.com/benchmarks/rbtree/lang/go/go.mod`
   - `https://ben-chmarks.com/benchmarks/rtree/lang/go/go.mod`
   - `https://ben-chmarks.com/benchmarks/skiplist/lang/go/go.mod`
   - `https://ben-chmarks.com/benchmarks/unionfind/lang/go/go.mod`

3. The benchmark README linked by the result pages for exact build commands: `https://ben-chmarks.com/README.md` — HTTP 404.

Other speculative build-file probes (`Makefile`, `Cargo.toml`, `build.zig`, `test.sh`, `tests.py`, etc.) also returned 404. They are not actually required by the published binding commands (Rust explicitly says “no Cargo”; C/C++/Zig compile drivers directly). The exhaustive exact URL/status inventory for all 612 probed paths is in `upstream-manifest.json`.

## Exact downloaded file inventory

All 198 files below are present under `benchmarks/`:

- `benchmarks/btree/PROMPT.md`
- `benchmarks/btree/lang/c/BINDING.md`
- `benchmarks/btree/lang/c/driver.c`
- `benchmarks/btree/lang/cpp/BINDING.md`
- `benchmarks/btree/lang/cpp/driver.cpp`
- `benchmarks/btree/lang/go/BINDING.md`
- `benchmarks/btree/lang/go/driver.go`
- `benchmarks/btree/lang/rust/BINDING.md`
- `benchmarks/btree/lang/rust/driver.rs`
- `benchmarks/btree/lang/zig/BINDING.md`
- `benchmarks/btree/lang/zig/driver.zig`
- `benchmarks/btree/solutions/gemini-4-neon_high/c/btree.c`
- `benchmarks/btree/solutions/gemini-4-neon_high/c/btree.h`
- `benchmarks/btree/solutions/gemini-4-neon_high/c/generation.log`
- `benchmarks/btree/solutions/gemini-4-neon_high/cpp/btree.hpp`
- `benchmarks/btree/solutions/gemini-4-neon_high/cpp/generation.log`
- `benchmarks/btree/solutions/gemini-4-neon_high/go/btree.go`
- `benchmarks/btree/solutions/gemini-4-neon_high/go/generation.log`
- `benchmarks/btree/solutions/gemini-4-neon_high/rust/btree.rs`
- `benchmarks/btree/solutions/gemini-4-neon_high/rust/generation.log`
- `benchmarks/btree/solutions/gemini-4-neon_high/zig/btree.zig`
- `benchmarks/btree/solutions/gemini-4-neon_high/zig/generation.log`
- `benchmarks/dlist/PROMPT.md`
- `benchmarks/dlist/lang/c/BINDING.md`
- `benchmarks/dlist/lang/c/driver.c`
- `benchmarks/dlist/lang/cpp/BINDING.md`
- `benchmarks/dlist/lang/cpp/driver.cpp`
- `benchmarks/dlist/lang/go/BINDING.md`
- `benchmarks/dlist/lang/go/driver.go`
- `benchmarks/dlist/lang/rust/BINDING.md`
- `benchmarks/dlist/lang/rust/driver.rs`
- `benchmarks/dlist/lang/zig/BINDING.md`
- `benchmarks/dlist/lang/zig/driver.zig`
- `benchmarks/dlist/solutions/gemini-4-neon_high/c/dlist.c`
- `benchmarks/dlist/solutions/gemini-4-neon_high/c/dlist.h`
- `benchmarks/dlist/solutions/gemini-4-neon_high/c/generation.log`
- `benchmarks/dlist/solutions/gemini-4-neon_high/cpp/dlist.hpp`
- `benchmarks/dlist/solutions/gemini-4-neon_high/cpp/generation.log`
- `benchmarks/dlist/solutions/gemini-4-neon_high/go/dlist.go`
- `benchmarks/dlist/solutions/gemini-4-neon_high/go/generation.log`
- `benchmarks/dlist/solutions/gemini-4-neon_high/rust/dlist.rs`
- `benchmarks/dlist/solutions/gemini-4-neon_high/rust/generation.log`
- `benchmarks/dlist/solutions/gemini-4-neon_high/zig/dlist.zig`
- `benchmarks/dlist/solutions/gemini-4-neon_high/zig/generation.log`
- `benchmarks/hashmap/PROMPT.md`
- `benchmarks/hashmap/lang/c/BINDING.md`
- `benchmarks/hashmap/lang/c/driver.c`
- `benchmarks/hashmap/lang/cpp/BINDING.md`
- `benchmarks/hashmap/lang/cpp/driver.cpp`
- `benchmarks/hashmap/lang/go/BINDING.md`
- `benchmarks/hashmap/lang/go/driver.go`
- `benchmarks/hashmap/lang/rust/BINDING.md`
- `benchmarks/hashmap/lang/rust/driver.rs`
- `benchmarks/hashmap/lang/zig/BINDING.md`
- `benchmarks/hashmap/lang/zig/driver.zig`
- `benchmarks/hashmap/solutions/gemini-4-neon_high/c/generation.log`
- `benchmarks/hashmap/solutions/gemini-4-neon_high/c/hashmap.c`
- `benchmarks/hashmap/solutions/gemini-4-neon_high/c/hashmap.h`
- `benchmarks/hashmap/solutions/gemini-4-neon_high/cpp/generation.log`
- `benchmarks/hashmap/solutions/gemini-4-neon_high/cpp/hashmap.hpp`
- `benchmarks/hashmap/solutions/gemini-4-neon_high/go/generation.log`
- `benchmarks/hashmap/solutions/gemini-4-neon_high/go/hashmap.go`
- `benchmarks/hashmap/solutions/gemini-4-neon_high/rust/generation.log`
- `benchmarks/hashmap/solutions/gemini-4-neon_high/rust/hashmap.rs`
- `benchmarks/hashmap/solutions/gemini-4-neon_high/zig/generation.log`
- `benchmarks/hashmap/solutions/gemini-4-neon_high/zig/hashmap.zig`
- `benchmarks/heap/PROMPT.md`
- `benchmarks/heap/lang/c/BINDING.md`
- `benchmarks/heap/lang/c/driver.c`
- `benchmarks/heap/lang/cpp/BINDING.md`
- `benchmarks/heap/lang/cpp/driver.cpp`
- `benchmarks/heap/lang/go/BINDING.md`
- `benchmarks/heap/lang/go/driver.go`
- `benchmarks/heap/lang/rust/BINDING.md`
- `benchmarks/heap/lang/rust/driver.rs`
- `benchmarks/heap/lang/zig/BINDING.md`
- `benchmarks/heap/lang/zig/driver.zig`
- `benchmarks/heap/solutions/gemini-4-neon_high/c/generation.log`
- `benchmarks/heap/solutions/gemini-4-neon_high/c/heap.c`
- `benchmarks/heap/solutions/gemini-4-neon_high/c/heap.h`
- `benchmarks/heap/solutions/gemini-4-neon_high/cpp/generation.log`
- `benchmarks/heap/solutions/gemini-4-neon_high/cpp/heap.hpp`
- `benchmarks/heap/solutions/gemini-4-neon_high/go/generation.log`
- `benchmarks/heap/solutions/gemini-4-neon_high/go/heap.go`
- `benchmarks/heap/solutions/gemini-4-neon_high/rust/generation.log`
- `benchmarks/heap/solutions/gemini-4-neon_high/rust/heap.rs`
- `benchmarks/heap/solutions/gemini-4-neon_high/zig/generation.log`
- `benchmarks/heap/solutions/gemini-4-neon_high/zig/heap.zig`
- `benchmarks/radix/PROMPT.md`
- `benchmarks/radix/lang/c/BINDING.md`
- `benchmarks/radix/lang/c/driver.c`
- `benchmarks/radix/lang/cpp/BINDING.md`
- `benchmarks/radix/lang/cpp/driver.cpp`
- `benchmarks/radix/lang/go/BINDING.md`
- `benchmarks/radix/lang/go/driver.go`
- `benchmarks/radix/lang/rust/BINDING.md`
- `benchmarks/radix/lang/rust/driver.rs`
- `benchmarks/radix/lang/zig/BINDING.md`
- `benchmarks/radix/lang/zig/driver.zig`
- `benchmarks/radix/solutions/gemini-4-neon_high/c/generation.log`
- `benchmarks/radix/solutions/gemini-4-neon_high/c/radix.c`
- `benchmarks/radix/solutions/gemini-4-neon_high/c/radix.h`
- `benchmarks/radix/solutions/gemini-4-neon_high/cpp/generation.log`
- `benchmarks/radix/solutions/gemini-4-neon_high/cpp/radix.hpp`
- `benchmarks/radix/solutions/gemini-4-neon_high/go/generation.log`
- `benchmarks/radix/solutions/gemini-4-neon_high/go/radix.go`
- `benchmarks/radix/solutions/gemini-4-neon_high/rust/generation.log`
- `benchmarks/radix/solutions/gemini-4-neon_high/rust/radix.rs`
- `benchmarks/radix/solutions/gemini-4-neon_high/zig/generation.log`
- `benchmarks/radix/solutions/gemini-4-neon_high/zig/radix.zig`
- `benchmarks/rbtree/PROMPT.md`
- `benchmarks/rbtree/lang/c/BINDING.md`
- `benchmarks/rbtree/lang/c/driver.c`
- `benchmarks/rbtree/lang/cpp/BINDING.md`
- `benchmarks/rbtree/lang/cpp/driver.cpp`
- `benchmarks/rbtree/lang/go/BINDING.md`
- `benchmarks/rbtree/lang/go/driver.go`
- `benchmarks/rbtree/lang/rust/BINDING.md`
- `benchmarks/rbtree/lang/rust/driver.rs`
- `benchmarks/rbtree/lang/zig/BINDING.md`
- `benchmarks/rbtree/lang/zig/driver.zig`
- `benchmarks/rbtree/solutions/gemini-4-neon_high/c/generation.log`
- `benchmarks/rbtree/solutions/gemini-4-neon_high/c/rbtree.c`
- `benchmarks/rbtree/solutions/gemini-4-neon_high/c/rbtree.h`
- `benchmarks/rbtree/solutions/gemini-4-neon_high/cpp/generation.log`
- `benchmarks/rbtree/solutions/gemini-4-neon_high/cpp/rbtree.hpp`
- `benchmarks/rbtree/solutions/gemini-4-neon_high/go/generation.log`
- `benchmarks/rbtree/solutions/gemini-4-neon_high/go/rbtree.go`
- `benchmarks/rbtree/solutions/gemini-4-neon_high/rust/generation.log`
- `benchmarks/rbtree/solutions/gemini-4-neon_high/rust/rbtree.rs`
- `benchmarks/rbtree/solutions/gemini-4-neon_high/zig/generation.log`
- `benchmarks/rbtree/solutions/gemini-4-neon_high/zig/rbtree.zig`
- `benchmarks/rtree/PROMPT.md`
- `benchmarks/rtree/lang/c/BINDING.md`
- `benchmarks/rtree/lang/c/driver.c`
- `benchmarks/rtree/lang/cpp/BINDING.md`
- `benchmarks/rtree/lang/cpp/driver.cpp`
- `benchmarks/rtree/lang/go/BINDING.md`
- `benchmarks/rtree/lang/go/driver.go`
- `benchmarks/rtree/lang/rust/BINDING.md`
- `benchmarks/rtree/lang/rust/driver.rs`
- `benchmarks/rtree/lang/zig/BINDING.md`
- `benchmarks/rtree/lang/zig/driver.zig`
- `benchmarks/rtree/solutions/gemini-4-neon_high/c/generation.log`
- `benchmarks/rtree/solutions/gemini-4-neon_high/c/rtree.c`
- `benchmarks/rtree/solutions/gemini-4-neon_high/c/rtree.h`
- `benchmarks/rtree/solutions/gemini-4-neon_high/cpp/generation.log`
- `benchmarks/rtree/solutions/gemini-4-neon_high/cpp/rtree.hpp`
- `benchmarks/rtree/solutions/gemini-4-neon_high/go/generation.log`
- `benchmarks/rtree/solutions/gemini-4-neon_high/go/rtree.go`
- `benchmarks/rtree/solutions/gemini-4-neon_high/rust/generation.log`
- `benchmarks/rtree/solutions/gemini-4-neon_high/rust/rtree.rs`
- `benchmarks/rtree/solutions/gemini-4-neon_high/zig/generation.log`
- `benchmarks/rtree/solutions/gemini-4-neon_high/zig/rtree.zig`
- `benchmarks/skiplist/PROMPT.md`
- `benchmarks/skiplist/lang/c/BINDING.md`
- `benchmarks/skiplist/lang/c/driver.c`
- `benchmarks/skiplist/lang/cpp/BINDING.md`
- `benchmarks/skiplist/lang/cpp/driver.cpp`
- `benchmarks/skiplist/lang/go/BINDING.md`
- `benchmarks/skiplist/lang/go/driver.go`
- `benchmarks/skiplist/lang/rust/BINDING.md`
- `benchmarks/skiplist/lang/rust/driver.rs`
- `benchmarks/skiplist/lang/zig/BINDING.md`
- `benchmarks/skiplist/lang/zig/driver.zig`
- `benchmarks/skiplist/solutions/gemini-4-neon_high/c/generation.log`
- `benchmarks/skiplist/solutions/gemini-4-neon_high/c/skiplist.c`
- `benchmarks/skiplist/solutions/gemini-4-neon_high/c/skiplist.h`
- `benchmarks/skiplist/solutions/gemini-4-neon_high/cpp/generation.log`
- `benchmarks/skiplist/solutions/gemini-4-neon_high/cpp/skiplist.hpp`
- `benchmarks/skiplist/solutions/gemini-4-neon_high/go/generation.log`
- `benchmarks/skiplist/solutions/gemini-4-neon_high/go/skiplist.go`
- `benchmarks/skiplist/solutions/gemini-4-neon_high/rust/generation.log`
- `benchmarks/skiplist/solutions/gemini-4-neon_high/rust/skiplist.rs`
- `benchmarks/skiplist/solutions/gemini-4-neon_high/zig/generation.log`
- `benchmarks/skiplist/solutions/gemini-4-neon_high/zig/skiplist.zig`
- `benchmarks/unionfind/PROMPT.md`
- `benchmarks/unionfind/lang/c/BINDING.md`
- `benchmarks/unionfind/lang/c/driver.c`
- `benchmarks/unionfind/lang/cpp/BINDING.md`
- `benchmarks/unionfind/lang/cpp/driver.cpp`
- `benchmarks/unionfind/lang/go/BINDING.md`
- `benchmarks/unionfind/lang/go/driver.go`
- `benchmarks/unionfind/lang/rust/BINDING.md`
- `benchmarks/unionfind/lang/rust/driver.rs`
- `benchmarks/unionfind/lang/zig/BINDING.md`
- `benchmarks/unionfind/lang/zig/driver.zig`
- `benchmarks/unionfind/solutions/gemini-4-neon_high/c/generation.log`
- `benchmarks/unionfind/solutions/gemini-4-neon_high/c/unionfind.c`
- `benchmarks/unionfind/solutions/gemini-4-neon_high/c/unionfind.h`
- `benchmarks/unionfind/solutions/gemini-4-neon_high/cpp/generation.log`
- `benchmarks/unionfind/solutions/gemini-4-neon_high/cpp/unionfind.hpp`
- `benchmarks/unionfind/solutions/gemini-4-neon_high/go/generation.log`
- `benchmarks/unionfind/solutions/gemini-4-neon_high/go/unionfind.go`
- `benchmarks/unionfind/solutions/gemini-4-neon_high/rust/generation.log`
- `benchmarks/unionfind/solutions/gemini-4-neon_high/rust/unionfind.rs`
- `benchmarks/unionfind/solutions/gemini-4-neon_high/zig/generation.log`
- `benchmarks/unionfind/solutions/gemini-4-neon_high/zig/unionfind.zig`

## Benchmark interfaces, operation semantics, and safe-Hirsel notes

Common rules in every `PROMPT.md`: implement the structure itself; standard library only; no third-party packages, foreign-language code, FFI, inline assembly, architecture-specific SIMD intrinsics, threads/processes, or process-wide runtime/allocator/GC tuning. Portable compiler/vector features, arrays, block copies and bit operations are fine. Memory must remain proportional to the high-water mark and be released in manual-memory languages. Unsafe/safety-for-speed language features are **permitted, not required**; nothing in the prompts requires unsafe pointer mutation where an index pool can express the same links directly.

### `btree` — B-tree

- Timed benchmark size `n`: **4,000,000 entries**.
- Correctness suite documented maximum: **100,000**.
- Driver cases: `insert_sequential`, `insert_random`, `get_hit`, `get_miss`, `range_short`, `range_long`, `delete_random`, `delete_sequential`, `mixed`, `churn`.

Required Rust-facing interface from `lang/rust/BINDING.md` (the other four bindings are shape-for-shape translations of the same operations):

```rust
pub struct BTree { /* ... */ }

impl BTree {
    pub fn new() -> Self;
    pub fn insert(&mut self, key: i64, value: i64) -> bool;
    pub fn get(&self, key: i64) -> Option<i64>;
    pub fn remove(&mut self, key: i64) -> bool;
    pub fn range(&self, lo: i64, hi: i64, out_keys: &mut [i64], out_vals: &mut [i64]) -> usize;
    pub fn len(&self) -> usize;
    pub fn height(&self) -> usize;
}
```

Exact operation semantics from `PROMPT.md`:

| Operation | Behaviour |
| --- | --- |
| `new()` | Create an empty tree. |
| `insert(key, value) -> bool` | If `key` is absent, add the entry and return `true`. If `key` is present, replace its value and return `false`. |
| `get(key) -> value or absent` | Return the value stored for `key`, or report that the key is absent. |
| `remove(key) -> bool` | If `key` is present, delete its entry and return `true`. Otherwise change nothing and return `false`. |
| `range(lo, hi, limit) -> entries` | Produce the entries with `lo <= key <= hi` (both bounds inclusive) in ascending key order, stopping after `limit` entries. If `lo > hi` or `limit` is 0 the result is empty. `lo` and `hi` need not be keys in the tree. |
| `len() -> count` | Number of entries in the tree. |
| `height() -> levels` | Number of levels: 0 for an empty tree, 1 when the root is a leaf, and so on. |

Complexity requirements, for a tree of `n` entries:

- `insert`, `get`, `remove`: `O(log n)`.
- `range`: `O(log n + m)` where `m` is the number of entries produced. It
  must walk the tree directly; it must not be built from repeated `get`s or
  from a scan that starts at the smallest key.
- `len`, `height`: `O(1)` or `O(log n)`.

A tree that has been emptied by `remove` must be fully usable again
(`len() == 0`, `height() == 0`, and later inserts work).

Safe-Hirsel relevance: Fixed-degree nodes (`t=16`, 31 keys/32 children maximum) fit fixed arrays well. Entries must live in internal nodes as well as leaves; no parent/sibling/leaf-chain links and no side index or lookup cache. The prompt says child pointers, but upstream accepted implementations use 32-bit pool indices (for example the Zig solution stores `children: [32]u32`), so a safe Hirsel arena/index-pool representation is consistent with the benchmark. Arrays, block copies and binary search are explicitly allowed.

### `dlist` — Doubly linked list

- Timed benchmark size `n`: **3,000,000 elements**.
- Correctness suite documented maximum: **100,000**.
- Driver cases: `push_back`, `insert_random`, `traverse`, `traverse_sequential`, `remove_random`, `move_to_front`, `queue`, `josephus`, `deque`, `mixed`.

Required Rust-facing interface from `lang/rust/BINDING.md` (the other four bindings are shape-for-shape translations of the same operations):

```rust
pub struct DList { /* ... */ }

impl DList {
    pub fn new() -> DList;
    pub fn push_front(&mut self, value: i64) -> u64;
    pub fn push_back(&mut self, value: i64) -> u64;
    pub fn insert_before(&mut self, node: u64, value: i64) -> u64;
    pub fn insert_after(&mut self, node: u64, value: i64) -> u64;
    pub fn remove(&mut self, node: u64) -> i64;
    pub fn pop_front(&mut self) -> Option<i64>;
    pub fn pop_back(&mut self) -> Option<i64>;
    pub fn move_to_front(&mut self, node: u64);
    pub fn front(&self) -> u64;            // 0 if the list is empty
    pub fn back(&self) -> u64;             // 0 if the list is empty
    pub fn next(&self, node: u64) -> u64;  // 0 if node is the last
    pub fn prev(&self, node: u64) -> u64;  // 0 if node is the first
    pub fn get(&self, node: u64) -> i64;
    pub fn len(&self) -> usize;
}
```

Exact operation semantics from `PROMPT.md`:

| Operation | Behaviour |
| --- | --- |
| `new()` | Create an empty list. |
| `push_front(value) -> handle` | Add a value as the new first element. |
| `push_back(value) -> handle` | Add a value as the new last element. |
| `insert_before(node, value) -> handle` | Add a value immediately before the given node. |
| `insert_after(node, value) -> handle` | Add a value immediately after the given node. |
| `remove(node) -> value` | Unlink the given node and return its value. |
| `pop_front() -> value or absent` | Remove the first element and return its value. Absent if the list is empty. |
| `pop_back() -> value or absent` | Remove the last element and return its value. Absent if the list is empty. |
| `move_to_front(node)` | Make the given node the first element, keeping its handle and value. Nothing changes if it already is the first. |
| `front() -> handle` | The first node, or `0` if the list is empty. |
| `back() -> handle` | The last node, or `0` if the list is empty. |
| `next(node) -> handle` | The node after the given one, or `0` if it is the last. |
| `prev(node) -> handle` | The node before the given one, or `0` if it is the first. |
| `get(node) -> value` | The value of the given node. |
| `len() -> count` | Number of elements in the list. |

Wherever an operation takes a `node`, the caller passes the handle of a node
that is currently in the list. The driver never passes `0` or a dead handle,
and the list need not detect it.

**Every operation is `O(1)`**, apart from the occasional growth of a node
pool, which must be amortised `O(1)` per added value.

A list that has been emptied must be fully usable again.

Safe-Hirsel relevance: Best safe-Hirsel fit: the prompt explicitly allows a link to be an index into a pool of nodes, and a plain growable array as the node pool. Handles may be index-plus-one, must be nonzero and stable while live, and removed-node memory must be reused (a free list is natural). The list order may exist only in the links: no array of elements in list order, position index/cache, lookup map, or skip links. Every operation is O(1) apart from amortised pool growth.

### `hashmap` — Hash map

- Timed benchmark size `n`: **2,000,000 entries**.
- Correctness suite documented maximum: **100,000**.
- Driver cases: `insert`, `update`, `get_hit`, `get_miss`, `get_dense`, `scan`, `delete_half`, `delete_all`, `mixed`, `churn`.

Required Rust-facing interface from `lang/rust/BINDING.md` (the other four bindings are shape-for-shape translations of the same operations):

```rust
pub struct HashMap { /* ... */ }

impl HashMap {
    pub fn new() -> Self;
    pub fn insert(&mut self, key: i64, value: i64) -> bool;
    pub fn get(&self, key: i64) -> Option<i64>;
    pub fn remove(&mut self, key: i64) -> bool;
    pub fn scan(&self, out_keys: &mut [i64], out_vals: &mut [i64]) -> usize;
    pub fn len(&self) -> usize;
    pub fn capacity(&self) -> usize;
}
```

Exact operation semantics from `PROMPT.md`:

| Operation | Behaviour |
| --- | --- |
| `new()` | Create an empty map with capacity 16. |
| `insert(key, value) -> bool` | If `key` is absent, add the entry and return `true`. If `key` is present, replace its value and return `false`. |
| `get(key) -> value or absent` | Return the value stored for `key`, or report that the key is absent. |
| `remove(key) -> bool` | If `key` is present, delete its entry and return `true`. Otherwise change nothing and return `false`. |
| `scan() -> entries` | Produce every entry exactly once, in any order. |
| `len() -> count` | Number of entries in the map. |
| `capacity() -> slots` | Current number of slots in the table. |

Complexity requirements, for a map of `n` entries:

- `insert`, `get`, `remove`: expected `O(1)`; an insert that grows the table
  is `O(n)`, amortised `O(1)`.
- `scan`: `O(capacity)`. It walks the table directly.
- `len`, `capacity`: `O(1)`.

A map that has been emptied by `remove` must be fully usable again
(`len() == 0`, lookups of absent keys terminate, and later inserts work).

Safe-Hirsel relevance: Best safe-Hirsel fit: one flat power-of-two table or a few parallel arrays. The exact multiply-high home slot is required: wrapping u64 multiplication by `0x9E3779B97F4A7C15`, then the top `b` bits. Probing is ordinary linear probing (not Robin Hood/cuckoo/group probing), capacity starts at 16, load never exceeds 7/8, growth doubles and never shrinks, and tombstone cleanup must not grow without bound. Reserved key values still must work as keys, so slot state must be separate or otherwise handled.

### `heap` — Binary heap

- Timed benchmark size `n`: **up to 3,000,000 entries**.
- Correctness suite documented maximum: **100,000**.
- Driver cases: `push_random`, `push_descending`, `build`, `pop_all`, `hold`, `replace`, `merge`, `top_k`, `sort_blocks`, `mixed`.

Required Rust-facing interface from `lang/rust/BINDING.md` (the other four bindings are shape-for-shape translations of the same operations):

```rust
pub struct Heap { /* ... */ }

impl Heap {
    pub fn new() -> Heap;
    pub fn build(keys: &[i64], values: &[i64]) -> Heap;
    pub fn push(&mut self, key: i64, value: i64);
    pub fn peek(&self) -> Option<(i64, i64)>;
    pub fn pop(&mut self) -> Option<(i64, i64)>;
    pub fn replace(&mut self, key: i64, value: i64) -> Option<(i64, i64)>;
    pub fn push_pop(&mut self, key: i64, value: i64) -> (i64, i64);
    pub fn len(&self) -> usize;
    pub fn slot(&self, i: usize) -> (i64, i64);
}
```

Exact operation semantics from `PROMPT.md`:

| Operation | Behaviour |
| --- | --- |
| `new()` | Create an empty heap. |
| `build(keys, values)` | Create a heap that contains the given `m` entries (`keys[i]` with `values[i]`), in `O(m)` time. The inputs are in no particular order and are not modified. |
| `push(key, value)` | Add an entry. |
| `peek() -> entry or absent` | The smallest entry, without removing it. Absent if the heap is empty. |
| `pop() -> entry or absent` | Remove and return the smallest entry. Absent if the heap is empty. |
| `replace(key, value) -> entry or absent` | Remove and return the smallest entry, then add `(key, value)`. The entry returned is the one that was smallest before the new one was added, so it may be larger than the new one. If the heap is empty, just add the entry and report absent. |
| `push_pop(key, value) -> entry` | Add `(key, value)`, then remove and return the smallest entry. The result is the new entry itself when the heap is empty or the new entry is not larger than the heap's smallest entry. |
| `len() -> count` | Number of entries in the heap. |
| `slot(i) -> entry` | The entry at position `i` of the tree (`0 <= i < len()`), as defined above. |

When several entries are equal, it does not matter which of them an operation
returns: they are indistinguishable.

Complexity requirements, for a heap of `n` entries:

- `push`: `O(log n)`, apart from the occasional growth of the array, which
  must be amortised `O(1)` per push.
- `pop`, `replace`, `push_pop`: `O(log n)`. `replace` and `push_pop` must
  each work along a single root-to-leaf path; they are not a `pop` followed
  by a `push`.
- `build`: `O(m)` for `m` entries (not `m` pushes).
- `peek`, `len`, `slot`: `O(1)`. `slot` is used only to check the heap and is
  never timed.

A heap that has been emptied by `pop` must be fully usable again.

Safe-Hirsel relevance: Best safe-Hirsel fit: one contiguous array or two parallel arrays, no per-entry allocation. It must be the binary array heap, not a library heap/priority queue/sort or another heap design. `build` must be O(m), and `replace`/`push_pop` must each sift along one path rather than pop+push. `slot(i)` exposes the internal heap order to the driver for verification but is never timed.

### `radix` — Radix tree

- Timed benchmark size `n`: **1,500,000 keys**.
- Correctness suite documented maximum: **100,000**.
- Driver cases: `insert`, `get_hit`, `get_miss`, `longest_prefix`, `prefix_count`, `autocomplete`, `scan`, `remove`, `mixed`, `churn`.

Required Rust-facing interface from `lang/rust/BINDING.md` (the other four bindings are shape-for-shape translations of the same operations):

```rust
pub struct RadixTree { /* ... */ }

impl RadixTree {
    pub fn new() -> Self;
    pub fn insert(&mut self, key: &[u8], value: i64) -> bool;
    pub fn get(&self, key: &[u8]) -> Option<i64>;
    pub fn remove(&mut self, key: &[u8]) -> bool;
    pub fn longest_prefix(&self, key: &[u8]) -> Option<(usize, i64)>;   // (length, value)
    pub fn prefix_count(&self, prefix: &[u8]) -> usize;
    pub fn prefix_values(&self, prefix: &[u8], out_values: &mut [i64]) -> usize;
    pub fn len(&self) -> usize;
    pub fn node_count(&self) -> usize;
    pub fn height(&self) -> usize;
}
```

Exact operation semantics from `PROMPT.md`:

| Operation | Behaviour |
| --- | --- |
| `new()` | Create an empty tree. |
| `insert(key, value) -> bool` | If `key` is absent, add it with `value` and return `true`. If it is present, replace its value and return `false`. |
| `get(key) -> value or absent` | The value stored for `key`, or absent. |
| `remove(key) -> bool` | If `key` is present, delete it and return `true`. Otherwise change nothing and return `false`. |
| `longest_prefix(key) -> (length, value) or absent` | Of all stored keys that are a prefix of `key` (`key` itself and the empty key included), the longest one: return its length in bytes and its value. Absent if no stored key is a prefix of `key`. |
| `prefix_count(prefix) -> count` | The number of stored keys that start with `prefix` (`prefix` itself included, if it is stored). `prefix_count("")` is `len()`. |
| `prefix_values(prefix, out_values, limit) -> count` | Write the values of the stored keys that start with `prefix` to `out_values`, in key order, stopping after `limit` values, and return the number written. With `limit` 0, or when no key starts with `prefix`, nothing is written and the result is 0. The buffer holds at least `limit` values. |
| `len() -> count` | Number of keys in the tree. |
| `node_count() -> count` | The number of nodes of the tree as defined under Structure, the root included: 1 for an empty tree. |
| `height() -> edges` | The largest number of edges on a path from the root down to a node: 0 when the root has no children, 1 when every key has one edge on its path, and so on. |

`prefix` arguments need not be keys, and need not end at a node: a prefix
that ends inside a label selects the subtree below that edge.

`node_count()` and `height()` describe the tree defined under Structure.
Since that tree is determined by the set of keys, every correct
implementation returns the same numbers, whatever its internal layout; if
your representation has other objects (for example separate leaf records, or
no node object for the root), count as defined above, not your objects.

Complexity requirements, for a tree of `n` keys and a key or prefix of `m`
bytes. A step from a node to its child for a given byte must take time
independent of `n` (a node has at most 256 children).

- `get`, `longest_prefix`: `O(m)`: one walk down from the root.
- `insert`, `remove`: `O(m)`, plus copying at most one label (when an edge
  is split or two labels are merged), plus the occasional growth of a
  node's child array.
- `prefix_count`: `O(m)`, using the subtree counts. It must not visit the
  keys it counts.
- `prefix_values`: `O(m)` to find where the prefix ends, then a walk that
  visits only the nodes on the paths to the values it produces and the
  nodes that it passes on the way. It must not be built from repeated
  `get`s, and must not collect more values than it returns or sort them.
- `len`: `O(1)`.
- `node_count`, `height`: may take `O(n)`. They are used only to check the
  tree and are never timed.

A tree that has been emptied by `remove` must be fully usable again
(`len() == 0`, `node_count() == 1`, `height() == 0`, and later inserts work).

Safe-Hirsel relevance: The main safe-Hirsel design work. Input keys are caller-owned byte views valid only for the call, so every byte retained by the tree must be copied. Labels are variable-length byte strings; child lookup may use sorted small arrays, a 256-entry table, or a bitmap+popcount, but must not use hashing. Index/pool nodes are consistent with upstream accepted solutions. No side index, hash table, sorted key array, lookup cache, or second copy of entries is allowed. Path compression must be maintained exactly in both directions: exact `node_count`/`height` are observable, including splits and merge-after-remove.

### `rbtree` — Red-black tree

- Timed benchmark size `n`: **1,500,000 entries**.
- Correctness suite documented maximum: **100,000**.
- Driver cases: `insert_sequential`, `insert_random`, `get_hit`, `get_miss`, `range_short`, `range_long`, `delete_random`, `delete_sequential`, `mixed`, `churn`.

Required Rust-facing interface from `lang/rust/BINDING.md` (the other four bindings are shape-for-shape translations of the same operations):

```rust
pub struct RBTree { /* ... */ }

impl RBTree {
    pub fn new() -> Self;
    pub fn insert(&mut self, key: i64, value: i64) -> bool;
    pub fn get(&self, key: i64) -> Option<i64>;
    pub fn remove(&mut self, key: i64) -> bool;
    pub fn range(&self, lo: i64, hi: i64, out_keys: &mut [i64], out_vals: &mut [i64]) -> usize;
    pub fn len(&self) -> usize;
    pub fn height(&self) -> usize;
}
```

Exact operation semantics from `PROMPT.md`:

| Operation | Behaviour |
| --- | --- |
| `new()` | Create an empty tree. |
| `insert(key, value) -> bool` | If `key` is absent, add the entry and return `true`. If `key` is present, replace its value and return `false`. |
| `get(key) -> value or absent` | Return the value stored for `key`, or report that the key is absent. |
| `remove(key) -> bool` | If `key` is present, delete its entry and return `true`. Otherwise change nothing and return `false`. |
| `range(lo, hi, limit) -> entries` | Produce the entries with `lo <= key <= hi` (both bounds inclusive) in ascending key order, stopping after `limit` entries. If `lo > hi` or `limit` is 0 the result is empty. `lo` and `hi` need not be keys in the tree. |
| `len() -> count` | Number of entries in the tree. |
| `height() -> levels` | Number of nodes on the longest path from the root down to a node with no children: 0 for an empty tree, 1 for a tree of one node, and so on. |

Complexity requirements, for a tree of `n` entries:

- `insert`, `get`, `remove`: `O(log n)`.
- `range`: `O(log n + m)` where `m` is the number of entries produced. It
  must walk the tree directly; it must not be built from repeated `get`s or
  from a scan that starts at the smallest key.
- `len`: `O(1)`.
- `height`: may take `O(n)`. It is used only to check the tree and is never
  timed.

A tree that has been emptied by `remove` must be fully usable again
(`len() == 0`, `height() == 0`, and later inserts work).

Safe-Hirsel relevance: Safe index pools are clearly acceptable in practice: the upstream Rust and Go solutions store nodes in arrays and use u32 child indices plus a NIL sentinel/free list, and they passed upstream. A node may contain key, value, colour, child links and optionally a parent link, but no threaded/next/prev links or side sorted array/index. Balance only by recolouring and rotations during insert/remove; no bulk rebuilds or lazy deletion.

### `rtree` — R-tree

- Timed benchmark size `n`: **400,000 rectangles**.
- Correctness suite documented maximum: **10,000**.
- Driver cases: `insert_random`, `insert_sorted`, `search_small`, `search_large`, `search_miss`, `point`, `nearest`, `remove`, `move`, `mixed`.

Required Rust-facing interface from `lang/rust/BINDING.md` (the other four bindings are shape-for-shape translations of the same operations):

```rust
pub struct RTree { /* ... */ }

impl RTree {
    pub fn new() -> Self;
    pub fn insert(&mut self, x0: i32, y0: i32, x1: i32, y1: i32, id: i32);
    pub fn remove(&mut self, x0: i32, y0: i32, x1: i32, y1: i32, id: i32) -> bool;
    pub fn search(&self, x0: i32, y0: i32, x1: i32, y1: i32, out_ids: &mut [i32]) -> usize;
    pub fn nearest(&mut self, x: i32, y: i32, k: usize, out_ids: &mut [i32]) -> usize;
    pub fn len(&self) -> usize;
    pub fn height(&self) -> usize;
    pub fn node_count(&self) -> usize;
}
```

Exact operation semantics from `PROMPT.md`:

| Operation | Behaviour |
| --- | --- |
| `new()` | Create an empty tree. |
| `insert(x0, y0, x1, y1, id)` | Add the entry: the rectangle `(x0, y0, x1, y1)` with `id`. The rectangle is valid and the id is not currently stored. |
| `remove(x0, y0, x1, y1, id) -> bool` | If an entry with exactly this rectangle and this id is stored, remove it and return `true`. Otherwise change nothing and return `false`. |
| `search(x0, y0, x1, y1, out_ids, cap) -> total` | Return `total`, the number of stored entries whose rectangles intersect the query rectangle `(x0, y0, x1, y1)`, and write the ids of `min(total, cap)` of them to `out_ids[0]`, `out_ids[1]`, ..., each id once, in any order. `total` is returned in full even when it is larger than `cap`. `cap` may be 0. |
| `nearest(x, y, k, out_ids) -> count` | Write the ids of the `count = min(k, len())` stored entries nearest to the point `(x, y)` to `out_ids[0 .. count)`, in ascending order of distance and, at equal distance, ascending id, and return `count`. `k` may be 0. |
| `len() -> count` | Number of stored entries. |
| `height() -> levels` | Number of levels of the tree: 0 for an empty tree, 1 when the root is a leaf, and one more for each level of internal nodes above the leaves. |
| `node_count() -> count` | Number of nodes in the tree, leaves and internal nodes. 0 for an empty tree, even if you keep an empty root node allocated. |

Query rectangles obey the same rules as stored rectangles, and the point
of `nearest` has `0 <= x, y < 2^20`. The result of `search` is a set, so its
order is free, and which ids are written when `total > cap` is free. The
result of `nearest` is fully determined: for each `count`, exactly one list
of ids is correct.

Complexity requirements, for a tree of `n` entries:

- `insert`: one path from the root to a leaf, plus the splits along it on
  the way back up (each `O(M^2)`).
- `remove`: searches only subtrees whose bounding rectangles contain the
  rectangle, plus condensing and the reinsertion of the set-aside entries.
- `search`: visits only nodes whose bounding rectangles intersect the query.
- `nearest`: must prune with the distances to the bounding rectangles; it
  must not examine every entry.
- `len`: `O(1)`. `height` and `node_count` may take `O(n)`; they are used
  only to check the tree and are never timed.

A tree that has been emptied by `remove` must be fully usable again.

Safe-Hirsel relevance: The prompt explicitly permits a pool of nodes addressed by index. The hard part is algorithmic exactness, not pointer safety: Guttman insertion, exact bounding rectangles, quadratic split, delete with condensing and level-correct reinsertion are all observable through results/bounds. No map from id/rectangle to leaf or other spatial side index is allowed; removal must search the tree. Temporary priority queues/stacks/sort inside one operation (especially `nearest`) are explicitly allowed even though the tree itself may not be a library structure.

### `skiplist` — Skip list

- Timed benchmark size `n`: **1,250,000 entries**.
- Correctness suite documented maximum: **50,000**.
- Driver cases: `insert_sequential`, `insert_random`, `get_hit`, `get_miss`, `range_short`, `range_long`, `delete_random`, `delete_sequential`, `mixed`, `churn`.

Required Rust-facing interface from `lang/rust/BINDING.md` (the other four bindings are shape-for-shape translations of the same operations):

```rust
pub struct SkipList { /* ... */ }

impl SkipList {
    pub fn new() -> Self;
    pub fn insert(&mut self, key: i64, value: i64) -> bool;
    pub fn get(&self, key: i64) -> Option<i64>;
    pub fn remove(&mut self, key: i64) -> bool;
    pub fn range(&self, lo: i64, hi: i64, out_keys: &mut [i64], out_vals: &mut [i64]) -> usize;
    pub fn len(&self) -> usize;
    pub fn height(&self) -> usize;
    pub fn level_count(&self, level: usize) -> usize;
}
```

Exact operation semantics from `PROMPT.md`:

| Operation | Behaviour |
| --- | --- |
| `new()` | Create an empty list. |
| `insert(key, value) -> bool` | If `key` is absent, add the entry and return `true`. If `key` is present, replace its value and return `false`. |
| `get(key) -> value or absent` | Return the value stored for `key`, or report that the key is absent. |
| `remove(key) -> bool` | If `key` is present, delete its entry and return `true`. Otherwise change nothing and return `false`. |
| `range(lo, hi, limit) -> entries` | Produce the entries with `lo <= key <= hi` (both bounds inclusive) in ascending key order, stopping after `limit` entries. If `lo > hi` or `limit` is 0 the result is empty. `lo` and `hi` need not be keys in the list. |
| `len() -> count` | Number of entries in the list. |
| `height() -> levels` | Number of levels in use: the height of the tallest node in the list, 0 for an empty list. |
| `level_count(level) -> count` | Number of nodes whose tower reaches level `level` (nodes of height greater than `level`). `level_count(0)` equals `len()`; for any `level >= height()` the result is 0. `level` can be any non-negative integer. |

Complexity requirements, for a list of `n` entries (expected, over the
random tower heights):

- `insert`, `get`, `remove`: expected `O(log n)`.
- `range`: expected `O(log n + m)` where `m` is the number of entries
  produced. It must search down through the levels for the first key
  `>= lo` and then walk level 0; it must not be built from repeated `get`s
  or from a scan that starts at the smallest key.
- `len`: `O(1)`.
- `height`: may take `O(n)`.
- `level_count(level)`: should take time proportional to the number of nodes
  it counts (walk the list of that level).
- `height` and `level_count` are used only to check the list and are never
  timed.

A list that has been emptied by `remove` must be fully usable again
(`len() == 0`, `height() == 0`, `level_count(0) == 0`, and later inserts
work).

Safe-Hirsel relevance: Safe arena/index links are consistent with upstream accepted C, C++ and Go implementations. Tower heights must be geometric (`1/8 <= p <= 1/2`, cap <=64 and large enough for 2^32 entries), driven by a self-written fixed-seed PRNG rather than library randomness, and never changed after insertion. Nodes have variable-height forward-only towers; unused/reused memory must be handled carefully. Size-classed pools are a natural safe-Hirsel representation. Removal is immediate, with no tombstones/lazy deletion and no backward links.

### `unionfind` — Union-find

- Timed benchmark size `n`: **4,000,000 elements**.
- Correctness suite documented maximum: **100,000**.
- Driver cases: `random_unions`, `chain`, `pairwise`, `find_deep`, `connected_same`, `connected_random`, `set_size`, `percolation`, `kruskal_small`, `mixed_small`.

Required Rust-facing interface from `lang/rust/BINDING.md` (the other four bindings are shape-for-shape translations of the same operations):

```rust
pub struct UnionFind { /* ... */ }

impl UnionFind {
    pub fn new(n: u32) -> UnionFind;        // new(n): elements 0 .. n-1, n may be 0
    pub fn find(&mut self, x: u32) -> u32;
    pub fn union(&mut self, a: u32, b: u32) -> bool;
    pub fn connected(&mut self, a: u32, b: u32) -> bool;
    pub fn set_size(&mut self, x: u32) -> u32;
    pub fn sets(&self) -> u32;
    pub fn len(&self) -> u32;
    pub fn parent(&self, x: u32) -> u32;
}
```

Exact operation semantics from `PROMPT.md`:

| Operation | Behaviour |
| --- | --- |
| `new(n)` | Create the structure for the elements `0 .. n-1`, each in a set of its own (`n` sets of one element). `n` may be 0. |
| `find(x) -> element` | The representative (root) of `x`'s set. Shortens the path from `x` to the root. |
| `union(a, b) -> bool` | If `a` and `b` are in different sets, merge the two sets into one, as described above, and return true. Otherwise (including when `a == b`) return false; nothing changes apart from path shortening. |
| `connected(a, b) -> bool` | Whether `a` and `b` are in the same set (`find(a) == find(b)`). |
| `set_size(x) -> count` | Number of elements in `x`'s set. |
| `sets() -> count` | Number of disjoint sets. |
| `len() -> count` | `n`, the number of elements. |
| `parent(x) -> element` | The parent link of `x`: `x` itself if `x` is a root. It changes nothing (no path shortening). |

Complexity requirements, for a structure of `n` elements:

- `new`: `O(n)`.
- `find`, `union`, `connected`, `set_size`: amortised `O(α(n))` (the inverse
  Ackermann function: near-constant), which the union heuristic and path
  shortening above give. Apart from searching for the roots, `union` is
  `O(1)`, and so is `set_size` (keep the size of every set at its root).
- `sets`, `len`, `parent`: `O(1)`. `parent` is used only to check the forest
  and is never timed.

Safe-Hirsel relevance: Simplest safe-Hirsel fit: the specification mandates flat arrays indexed by element and a small constant number of arrays. `find` is mutating because every root search must compress, halve or split the path; union must be by size or rank. `parent` is a non-mutating inspection hook used only for validation. No per-set objects, member lists, maps or find caches. This should be the easiest first port.

## Step 2 readiness assessment

Ready, with two caveats to carry forward:

1. Port the driver shape exactly: each driver uses `<case|all> <n> <reps> <warmup>`, emits the same JSON schema, keeps setup/verification outside the timed region, and uses wrapping unsigned arithmetic for checksums. `radix` is the only byte-string interface; the rest are integer interfaces.
2. Because upstream `run-tests` is unavailable, Step 2 should use `tools/test_peers.py` plus a Hirsel-included differential harness. The peer outputs in `test-results/raw/` provide local reference fingerprints for all five languages; preferably compare Hirsel against the consensus rather than trusting only its internal verifier.
3. Suggested port order: `unionfind` → `heap`/`hashmap` → `dlist` → `rbtree`/`btree` → `skiplist` → `rtree` → `radix`. This orders by representation/interface risk while still covering flat arrays, handles/pools, tree recursion or explicit stacks, deterministic PRNG/towers, exact spatial algorithms, and byte-copying compressed paths.

No blocker to starting the 9 `driver.hirsel` + `BINDING.md` ports.

## Timing cache

For reuse, each driver needs a sibling `build.json` recording its lowercase `binary_sha256` and nonempty `build_flags` array with the exact compiler command. The peer builder writes this at build time. An externally supplied driver without a matching build record runs fresh every time.
