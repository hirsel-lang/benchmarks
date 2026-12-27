# Hirsel binding

Write `hashmap.hirsel` using Hirsel's standard library. The driver and solution
are in one package. `hirsel.hdata` maps `driver.hirsel` to `main` and
`hashmap.hirsel` to `bench.hashmap`. The driver calls `bench.hashmap.insert(..)`
and the other functions by module path.

```hirsel
pub opaque type HashMap { /* private fields */ }

pub fn new() -> HashMap
pub fn insert(mut m: HashMap, key: i64, value: i64) -> bool
pub fn get(m: HashMap, key: i64) -> Option[i64]
pub fn remove(mut m: HashMap, key: i64) -> bool
pub fn scan(m: HashMap, mut out_keys: List[i64], mut out_vals: List[i64]) -> u64
pub fn len(m: HashMap) -> u64
pub fn capacity(m: HashMap) -> u64
```

- `insert` returns true for a new key and false when it replaces a value.
  `get` returns `None` for a missing key. `remove` returns true if it deletes
  an entry.
- `scan` overwrites `out_keys[i]` and `out_vals[i]` for each entry in any
  order and returns `len(m)`. Both lists already have at least that many
  elements. Keep their lengths and storage so the driver can reuse them.
- Use flat list storage for the table. Implement the probing and fixed hash
  from the benchmark prompt. All storage is released when the map goes out
  of scope.
- Use ordinary list allocation. Allocation refusal raises `Capacity` through
  the language failure mechanism. The signatures use direct return values.

Build and run commands used by the benchmark.

```sh
hirsel build . --frozen -o driver
./driver <case|all> <n> <reps> <warmup>
./run-tests ./hashmap.hirsel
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
