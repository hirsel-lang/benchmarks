# Hirsel binding

Write `rtree.hirsel`. The package manifest maps `driver.hirsel` to `main` and
`rtree.hirsel` to `rtree`. The driver calls the exported functions as
`rtree.new()`, `rtree.insert(mut t, ...)`, and so on.

```hirsel
pub type RTree { /* fields of your choice */ }

pub fn new() -> RTree
pub fn insert(mut t: RTree, x0: i32, y0: i32, x1: i32, y1: i32, id: i32)
pub fn remove(mut t: RTree, x0: i32, y0: i32, x1: i32, y1: i32, id: i32) -> bool
pub fn search(t: RTree, x0: i32, y0: i32, x1: i32, y1: i32, mut out_ids: List[i32]) -> u64
pub fn nearest(mut t: RTree, x: i32, y: i32, k: u64, mut out_ids: List[i32]) -> u64
pub fn len(t: RTree) -> u64
pub fn height(t: RTree) -> u64
pub fn node_count(t: RTree) -> u64
```

- Coordinates are in `[0, 2^20)` and ids are in `[0, 2^31)`. The driver
  passes valid closed rectangles and inserts only ids that are absent.
- `search` returns the total match count. It writes `min(total, list.len(out_ids))`
  distinct matching ids to the start of the existing buffer in any order.
  The driver may pass an empty buffer to count matches.
- `nearest` writes and returns `min(k, len(t))` ids, ordered by squared
  distance and then by ascending id. The buffer has at least `k` slots.
  The mutable tree parameter permits reusable scratch storage.
- Write output slots by index and preserve the buffer length. The driver
  reuses its output lists.
- `len`, `height`, and `node_count` return 0 for the empty tree. Dropping
  the tree must release all memory. The driver never clones it.
- Follow the storage rules in [the benchmark specification](../../PROMPT.md).
  Plain lists may hold a node pool. Core or std maps and sets may not hold
  the entries or nodes. A priority queue or list may hold query scratch.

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
