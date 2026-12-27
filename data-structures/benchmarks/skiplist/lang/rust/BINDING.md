# Rust binding

Write `skiplist.rs` (edition 2024, standard library only, no Cargo). The
driver is the crate root and declares `mod skiplist;`, then uses
`skiplist::SkipList`. Any further `.rs` files you add must be declared from
`skiplist.rs` (for example `#[path = "node.rs"] mod node;`).

```rust
pub struct SkipList { /* ... */ }

impl SkipList {
    pub fn new() -> Self;
    pub fn insert(&mut self, key: i64, value: i64) -> bool;
    pub fn get(&self, key: i64) -> Option<i64>;
    pub fn remove(&mut self, key: i64) -> bool;
    pub fn range(&self, lo: i64, hi: i64, out_keys: &mut [i64], out_vals: &mut [i64]) -> usize;
    pub fn len(&self) -> usize;
    pub fn height(&self) -> usize;
    pub fn level_count(&self, level: usize) -> usize;
}
```

- `range`: `out_keys` and `out_vals` have the same length, which is the
  `limit`. Write the i-th matching entry to `out_keys[i]` and `out_vals[i]`
  and return the number of entries written.
- `level_count` may be called with any level from 0 to `height()` inclusive,
  including levels at or above your maximum height; it returns 0 for any
  level `>= height()`.
- Dropping the list must release all memory.

Build and run commands used by the benchmark:

```
rustc --edition 2024 -C opt-level=3 -C target-cpu=native -C codegen-units=1 -o driver driver.rs
./driver <case> <n> <reps> <warmup>
```
