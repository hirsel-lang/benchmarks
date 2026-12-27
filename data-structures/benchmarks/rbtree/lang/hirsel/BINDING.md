# Hirsel binding

Write `rbtree.hirsel` using the Hirsel standard library. Include any helper
definitions in that file. The manifest maps it to module `rbtree` and
runs `main.main` from `driver.hirsel`.

```hirsel
pub type RBTree { /* ... */ }

pub fn new() -> RBTree
pub fn insert(mut t: RBTree, key: i64, value: i64) -> bool
pub fn get(t: RBTree, key: i64) -> Option[i64]
pub fn remove(mut t: RBTree, key: i64) -> bool
pub fn range(t: RBTree, lo: i64, hi: i64, mut out_keys: List[i64], mut out_vals: List[i64]) -> u64
pub fn len(t: RBTree) -> u64
pub fn height(t: RBTree) -> u64
```

- The driver passes equal-length, reusable output lists to `range`. Their
  length is the limit. Write matching entries in ascending key order for
  the inclusive interval `[lo, hi]`, starting at index 0. Return the number
  written. Keep both list lengths fixed. Return 0 if `lo > hi` or the limit
  is 0.
- `insert` returns `true` for a new key and `false` when it replaces an
  existing value. `remove` returns whether it removed a key.
- `len` and `height` are `u64` counts. `height` is 0 for an empty tree
  the number of nodes on the longest root-to-node path otherwise.
- Keep node storage owned by the tree so dropping it releases all memory.
- `list.push` returns `()` and raises `Capacity` on refused growth. Keep
  the operation signatures above.

The prebuilt toolchain path is in `STEP1-SUMMARY.md`. Build and invoke the
driver with these commands.

```sh
hirsel build . --frozen -o driver
./driver <case|all> <n> <reps> <warmup>
```

`Args` is supplied automatically. Add `--release` for timing builds.

Run `./run-tests` for the five-peer correctness matrix. It defaults to
`./rbtree.hirsel` and accepts an explicit solution path and `--release`.

### Profiling

Use `hirsel prof` on optimized builds; it names Hirsel functions and lines.
Do not reverse-engineer `objdump` output with hashed symbols.

```sh
hirsel prof run . --release \
    --pmu cycles,branch-misses --out prof.hprof -- <case> <n> <reps> <warmup>
hirsel prof top prof.hprof
```
