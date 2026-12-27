# Rust binding

Write `hashmap.rs` (edition 2024, standard library only, no Cargo). The driver
is the crate root and declares `mod hashmap;`, then uses `hashmap::HashMap`.
Any further `.rs` files you add must be declared from `hashmap.rs`
(for example `#[path = "table.rs"] mod table;`).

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

- `scan`: write the i-th entry visited to `out_keys[i]` and `out_vals[i]` and
  return the number of entries written, which is `len()`. Both slices hold at
  least that many elements.
- Dropping the map must release all memory.
- This `HashMap` is your own type; `std::collections::HashMap` must not be
  used.

Build and run commands used by the benchmark:

```
rustc --edition 2024 -C opt-level=3 -C target-cpu=native -C codegen-units=1 -o driver driver.rs
./driver <case> <n> <reps> <warmup>
```
