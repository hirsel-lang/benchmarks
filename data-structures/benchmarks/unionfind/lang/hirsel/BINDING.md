# Hirsel binding

Write `unionfind.hirsel` using Hirsel's standard library. The driver and solution
are in one package. `hirsel.hdata` maps `driver.hirsel` to `main` and
`unionfind.hirsel` to `bench.unionfind`. The driver calls `bench.unionfind.find(..)`
and the other functions by module path.

```hirsel
pub opaque type UnionFind { /* private fields */ }

pub fn new(n: u32) -> UnionFind
pub fn find(mut uf: UnionFind, x: u32) -> u32
pub fn union(mut uf: UnionFind, a: u32, b: u32) -> bool
pub fn connected(mut uf: UnionFind, a: u32, b: u32) -> bool
pub fn set_size(mut uf: UnionFind, x: u32) -> u32
pub fn sets(uf: UnionFind) -> u32
pub fn len(uf: UnionFind) -> u32
pub fn parent(uf: UnionFind, x: u32) -> u32
```

- Elements and counts use `u32`. `new(n)` starts with `n` singleton sets,
  where `0 <= n < 2^31`. List indices use `u64`; widen an element with
  `int.widen` at an index expression or in a typed local.
- `find`, `union`, `connected` and `set_size` shorten paths. `union` returns
  true when it joins two different sets. `parent` reads the actual parent
  link and returns `x` when `x` is a root.
- Use a small fixed number of flat lists to store links and root metadata.
  Allocate them in `new`. All storage is released when the structure goes
  out of scope.
- Use ordinary list allocation. Allocation refusal raises `Capacity` through
  the language failure mechanism. The signatures use direct return values.

Build and run commands used by the benchmark.

```sh
hirsel build . --frozen -o driver
./driver <case|all> <n> <reps> <warmup>
./run-tests ./unionfind.hirsel
```

Pass `--release` to `run-tests` to check an optimized build.

### Profiling

Use `hirsel prof` on optimized builds; it names Hirsel functions and lines.
Do not reverse-engineer `objdump` output with hashed symbols.

```sh
hirsel prof run . --release \
    --pmu cycles,branch-misses --out prof.hprof -- <case> <n> <reps> <warmup>
hirsel prof top prof.hprof
```
