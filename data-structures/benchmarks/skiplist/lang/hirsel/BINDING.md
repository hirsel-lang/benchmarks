# Hirsel binding

Write `skiplist.hirsel`. The package manifest maps `driver.hirsel` to module
`main` and `skiplist.hirsel` to module `skiplist`; the driver calls the
functions below as `skiplist.new()`, `skiplist.insert(...)`, and so on.

```hirsel
pub type SkipList { /* ... */ }

pub fn new() -> SkipList
pub fn insert(mut t: SkipList, key: i64, value: i64) -> bool
pub fn get(t: SkipList, key: i64) -> Option[i64]
pub fn remove(mut t: SkipList, key: i64) -> bool
pub fn range(t: SkipList, lo: i64, hi: i64, mut out_keys: List[i64], mut out_vals: List[i64]) -> u64
pub fn len(t: SkipList) -> u64
pub fn height(t: SkipList) -> u64
pub fn level_count(t: SkipList, level: u64) -> u64
```

- The driver passes equal-length `out_keys` and `out_vals` and their length is
  the limit. Write each entry by index into the existing slots and return
  the number written. Preserve the buffer lengths. The limit may be 0.
- The range includes both bounds. It is empty when `lo > hi`.
- `level_count` returns 0 for every level at or above `height()`. The driver
  checks tower statistics and uses the range results to check key order.
- Dropping the list must release all memory. The driver never clones it.
- Follow [the benchmark specification](../../PROMPT.md) for tower heights,
  random number generation, and permissible storage.

Hirsel uses `u64` for lengths and indices. Allocation in `list.push` or
`list.reserve` can raise the `Capacity` failure. Let it fail the run or use
`list.try_reserve` for recovery within the operation. Keep the signatures above.

Build and run the driver from this directory with the solution in place.

```sh
hirsel build . --frozen -o driver
./driver <case|all> <n> <reps> <warmup>
./run-tests [path/to/solution.hirsel] [--release]
```

The native launcher supplies `Args`. Use `./run-tests --release` for an optimized build.

### Profiling

Use `hirsel prof` on optimized builds; it names Hirsel functions and lines.
Do not reverse-engineer `objdump` output with hashed symbols.

```sh
hirsel prof run . --release \
    --pmu cycles,branch-misses --out prof.hprof -- <case> <n> <reps> <warmup>
hirsel prof top prof.hprof
```
