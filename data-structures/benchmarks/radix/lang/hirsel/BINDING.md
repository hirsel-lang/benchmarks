# Hirsel binding

Write `radix.hirsel`. The package manifest maps `driver.hirsel` to `main` and
`radix.hirsel` to `radix`. The driver calls the exported functions as
`radix.new()`, `radix.insert(mut t, ...)`, and so on.

```hirsel
pub type RadixTree { /* fields of your choice */ }

pub fn new() -> RadixTree
pub fn insert(mut t: RadixTree, key: Bytes, value: i64) -> bool
pub fn get(t: RadixTree, key: Bytes) -> Option[i64]
pub fn remove(mut t: RadixTree, key: Bytes) -> bool
pub fn longest_prefix(t: RadixTree, key: Bytes) -> Option[(u64, i64)]
pub fn prefix_count(t: RadixTree, prefix: Bytes) -> u64
pub fn prefix_values(t: RadixTree, prefix: Bytes, mut out_values: List[i64]) -> u64
pub fn len(t: RadixTree) -> u64
pub fn node_count(t: RadixTree) -> u64
pub fn height(t: RadixTree) -> u64
```

- `Bytes` is `List[u8]`. The plain parameter mode accepts a borrowed view.
  The caller's byte buffer is valid for the call and may be reused afterwards.
  Copy the bytes you retain, for example with `list.append(mut owned, key)`.
  Keys and prefixes may be empty, contain any byte, and run up to 255 bytes.
- `insert` returns true for a new key and false when replacing a value.
  `remove` returns true only when it deletes a stored key.
- `longest_prefix` returns the length in bytes and the value of the longest
  stored prefix. `None` represents absence.
- `prefix_values` writes up to `list.len(out_values)` values into the existing
  slots in unsigned lexicographic key order and returns the number written.
  Preserve the buffer length. The driver may pass a zero-length list.
- `node_count` includes the root, so the empty tree has one node and height
  zero. Height counts edges. Dropping the tree releases all memory.
- Follow the storage rules in [the benchmark specification](../../PROMPT.md).
  Plain lists may hold nodes and labels. Build the compressed trie without
  library maps, sets, or sorting routines.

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
