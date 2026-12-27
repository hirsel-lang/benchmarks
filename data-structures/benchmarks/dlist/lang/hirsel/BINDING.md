# Hirsel binding

Write `dlist.hirsel` using the Hirsel standard library. Include any helper
definitions in that file. The manifest maps it to module `dlist` and
runs `main.main` from `driver.hirsel`.

```hirsel
pub type DList { /* ... */ }

pub fn new() -> DList
pub fn push_front(mut l: DList, value: i64) -> u64
pub fn push_back(mut l: DList, value: i64) -> u64
pub fn insert_before(mut l: DList, node: u64, value: i64) -> u64
pub fn insert_after(mut l: DList, node: u64, value: i64) -> u64
pub fn remove(mut l: DList, node: u64) -> i64
pub fn pop_front(mut l: DList) -> Option[i64]
pub fn pop_back(mut l: DList) -> Option[i64]
pub fn move_to_front(mut l: DList, node: u64)
pub fn front(l: DList) -> u64
pub fn back(l: DList) -> u64
pub fn next(l: DList, node: u64) -> u64
pub fn prev(l: DList, node: u64) -> u64
pub fn get(l: DList, node: u64) -> i64
pub fn len(l: DList) -> u64
```

- Handles are nonzero `u64` values. A handle stays stable while its node is
  live. You may reuse it after removal.
- `front` and `back` return `0` for an empty list. `next` and `prev`
  return `0` at the corresponding end.
- `pop_front` and `pop_back` return `None` for an empty list.
- Keep node storage owned by `DList` so dropping it releases all memory.
  Follow the representation constraints in `PROMPT.md`.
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
`./dlist.hirsel` and accepts an explicit solution path and `--release`.

### Profiling

Use `hirsel prof` on optimized builds; it names Hirsel functions and lines.
Do not reverse-engineer `objdump` output with hashed symbols.

```sh
hirsel prof run . --release \
    --pmu cycles,branch-misses --out prof.hprof -- <case> <n> <reps> <warmup>
hirsel prof top prof.hprof
```
