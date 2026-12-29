# lang-bench (`substrate`)

Pure idiomatic Hirsel port of the **`benchmarks/substrate/`** suite from
[terraphim/lang-bench](https://github.com/terraphim/lang-bench) ("Same bits, or no score"),
benchmarked head-to-head against the upstream Rust reference via the interleaved
`interleave.py` harness.

- **Pinned upstream commit:** `efa484a8c3424328f6a698fc8c8613776ef7789b` (2026-12-29)
- **Upstream license:** Apache-2.0 for code (`reference/rust/`, `harness/interleave.py`); see [NOTICE](NOTICE)

## Workloads

All workloads follow upstream `METHOD.md` with zero untimed warmup scans and
environment-configurable seeds (`WORD_SEED_MUL`, `AC_HAY_SEED`, `BT_SEED`, `RM_ITERS`):

1. **Aho-Corasick** (`ac_build_ns`, `ac_scan_ns`, `ac_hits`) — 500 patterns
   (4–15 lowercase ASCII letters via LCG `i * WORD_SEED_MUL`), 1 MiB haystack
   (`AC_HAY_SEED`), timed automaton build plus 10 timed overlapping scans.
   - Hirsel implementation ([ac.hirsel](ac.hirsel)): byte-class DFA (`Inline[u8, 256]`)
     with power-of-two row stride, packed `u32` transitions (bit 31 = match flag),
     and a single `List[AcHit]` buffer cleared and reused across the 10 scans.
2. **Hashing** (`ahash_ns`, `fxhash_ns`, `hash_sink`) — 1,000,000 keys
   (8–31 lowercase ASCII letters), exact **aHash 0.8.12**
   (`RandomState::with_seeds(0, 0, 0, 0)`, folded-multiply path) and **FxHasher**
   (`rustc-hash 2.1.3`), XOR-folded into `ahash_sink:fxhash_sink`.
   - Hirsel implementation ([hash.hirsel](hash.hirsel)): exact byte-for-byte
     implementations using `int.mul_wide`, `list.word_le`, and `int.rotate_left`.
   - Note on `x86-64-v3`: `x86-64-v3` does **not** enable AES-NI, so both stock
     `cargo build --release --locked` and `RUSTFLAGS="-C target-cpu=x86-64-v3"`
     execute aHash 0.8.12's folded-multiply path and produce identical `hash_sink` bits.
3. **Ordered map** (`bt_insert_ns`, `bt_get_ns`, `bt_remove_ns`, `bt_iter_ns`, `bt_sink`) —
   `i64 -> u64` ordered map, 200k inserts, 200k lookups, `RM_ITERS` (default 100k)
   removals, and an ordered walk producing `hits:removed:sum`.
   - Hirsel implementation ([btree.hirsel](btree.hirsel)): cache-aligned flat SoA
     B+ tree (`STRIDE=64`, `MAX_KEYS=62`, `MIN_KEYS=31`) with a separate interior
     node pool, branchless binary search, inline path stack, and flat leaf scan.

## Commands

```bash
# Run package laws (includes all 3 METHOD.md seed sets asserted against Rust constants)
make -C lang-bench test

# Build release binaries (x86-64-v3 and baseline)
make -C lang-bench build
make -C lang-bench build-baseline

# Build Rust + Hirsel and verify bit-for-bit parity across Default, Seed A, and Seed B
python3 lang-bench/run.py --verify-only

# Full deterministic run (suitable for automated compiler-kit scoring / score-kit)
python3 lang-bench/run.py \
  --hirsel "$HOME/.cache/hirsel/compiler-kit/hirsel" \
  --target-cpu x86-64-v3 \
  --rust-target-cpu x86-64-v3 \
  --rounds 11 \
  --seed 12345 \
  --pin-cpu 3 \
  --summary-json summary.json
```

Pass `--rust-target-cpu stock` to compare against upstream's unflagged
`cargo build --release --locked` build.

## Bit-for-Bit Seed Verification

Verified bit-for-bit identical between Rust (`rustc 1.99.1`, both `x86-64-v3` and
`stock`) and Hirsel (`1af6fe6e6c1e`, both `x86-64-v3` and `baseline`), and locked
as executable package laws in [laws.hirsel](laws.hirsel):

| Seed Set | Environment | `ac_hits` | `hash_sink` | `bt_sink` | Status |
|---|---|---:|---|---|---|
| **Default** | `WORD_SEED_MUL=2654435761 AC_HAY_SEED=7 BT_SEED=11400714819323198485 RM_ITERS=100000` | `841350` | `11301470468987156445:564254278625338495` | `44189:20760:1993056232726732516` | Exact match |
| **Seed A** | `WORD_SEED_MUL=12345 AC_HAY_SEED=99 BT_SEED=42 RM_ITERS=70000` | `841920` | `10051075873315552006:300594504347704601` | `44383:14626:13089318882954355711` | Exact match |
| **Seed B** | `WORD_SEED_MUL=99991 AC_HAY_SEED=4242 BT_SEED=987654321 RM_ITERS=50000` | `843700` | `16841788470046538033:11850651856068733779` | `43876:10797:10978404095042816444` | Exact match |

## Initial Pinned P-Core Results

Measured via `harness/interleave.py --languages Rust,Hirsel --rounds 11 --seed 12345 --pin-cpu 3`
on `bazelbox-04` (13th Gen Intel Core i9-13900, Linux 7.0.0, P-core CPU 3):

- **Hirsel:** `0.0.0-dev (1af6fe6e6c)`, compiler digest `505c439ecc2b`, `--release --target-cpu x86-64-v3 --locked --offline --local`
- **Rust:** `rustc 1.99.1 (58cf8f9c3 2026-10-13)`, `cargo build --release --locked --bin bench` with `RUSTFLAGS="-C target-cpu=x86-64-v3"` (plus stock unflagged build reported alongside)

| Metric | Rust `x86-64-v3` (ms) | Hirsel `x86-64-v3` (ms) | Ratio (Hirsel / Rust) | Rust `stock` (ms) | Ratio vs Stock |
|---|---:|---:|---:|---:|---:|
| `ac_build_ns` | 0.413 | 0.463 | 1.12x | 0.416 | 1.11x |
| `ac_scan_ns` | 45.353 | **38.929** | **0.86x** | 45.578 | 0.85x |
| `ahash_ns` | 4.016 | **3.106** | **0.77x** | 3.835 | 0.81x |
| `fxhash_ns` | 3.616 | **2.770** | **0.77x** | 3.454 | 0.82x |
| `bt_insert_ns` | 17.533 | **15.533** | **0.89x** | 17.816 | 0.88x |
| `bt_get_ns` | 16.143 | **8.580** | **0.53x** | 15.530 | 0.56x |
| `bt_remove_ns` | 8.093 | **5.065** | **0.63x** | 8.247 | 0.64x |
| `bt_iter_ns` | 0.466 | **0.112** | **0.24x** | 0.466 | 0.24x |
| **Geomean (8 metrics)** | — | — | **0.669x** | — | **0.684x** |

*Ratio < 1.00x means Hirsel is faster than Rust.*

### Paired `perf stat` (5 runs, `taskset -c 3`, full process)

| Binary | `cpu_core/cycles/u` | `cpu_core/instructions/u` | IPC | Ratio vs Rust (cycles / insns) |
|---|---:|---:|---:|---:|
| Rust (`x86-64-v3`) | 700,097,236 (±0.19%) | 1,889,050,046 (±0.00%) | 2.70 | 1.000x / 1.000x |
| Hirsel (`x86-64-v3`) | **474,437,539** (±0.36%) | **1,190,065,261** (±0.00%) | 2.51 | **0.678x / 0.630x** |
