# Hirsel binding

Write `heap.hirsel` (Hirsel, core library only). The driver and this file are
in one package; `hirsel.hdata` maps `driver.hirsel` to module `main` and
`heap.hirsel` to module `bench.heap` (nested because core already has a
`heap` module). The driver calls the functions below as `bench.heap.push(..)`,
`bench.heap.pop(..)`, and so on. Hirsel has no methods or imports.

```hirsel
pub opaque type Heap { /* representation chosen by the implementation */ }

pub fn new() -> Heap
pub fn build(keys: List[i64], values: List[i64]) -> Heap
pub fn push(mut h: Heap, key: i64, value: i64)
pub fn peek(h: Heap) -> Option[(i64, i64)]
pub fn pop(mut h: Heap) -> Option[(i64, i64)]
pub fn replace(mut h: Heap, key: i64, value: i64) -> Option[(i64, i64)]
pub fn push_pop(mut h: Heap, key: i64, value: i64) -> (i64, i64)
pub fn len(h: Heap) -> u64
pub fn slot(h: Heap, i: u64) -> (i64, i64)
```

- An entry is the tuple `(key, value)`, both signed 64-bit integers.
- `build` creates a heap of `(keys[i], values[i])`. The two lists have the
  same length, which may be 0. Their parameters are views: they remain owned
  by the caller, must not be modified, and must not be retained.
- `replace` returns `None` if the heap was empty (the entry is still added).
- `len` and `slot` use `u64` indexes/counts. `slot(i)` requires `i < len()`.
- Use ordinary list allocation. Allocation refusal raises `Capacity` through
  the language failure mechanism. The signatures use direct return values.
- All heap storage is released when the heap goes out of scope.
- `core`'s `heap` module must not be used or wrapped. Write the binary heap
  yourself in flat list storage.

Build and run commands used by the local harness:

```
hirsel build . --frozen -o driver
./driver <case|all> <n> <reps> <warmup>
```

The launcher supplies `Args` automatically. Run `./run-tests ./heap.hirsel`
to check the full peer matrix. Pass `--release` to check an optimized build.

### Profiling

Use `hirsel prof` on optimized builds; it names Hirsel functions and lines.
Do not reverse-engineer `objdump` output with hashed symbols.

```sh
hirsel prof run . --release \
    --pmu cycles,branch-misses --out prof.hprof -- <case> <n> <reps> <warmup>
hirsel prof top prof.hprof
```
