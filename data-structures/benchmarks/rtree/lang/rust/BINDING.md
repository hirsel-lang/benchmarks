# Rust binding

Write `rtree.rs` (edition 2024, standard library only, no Cargo). The driver
is the crate root and declares `mod rtree;`, then uses `rtree::RTree`. Any
further `.rs` files you add must be declared from `rtree.rs`
(for example `#[path = "split.rs"] mod split;`).

```rust
pub struct RTree { /* ... */ }

impl RTree {
    pub fn new() -> Self;
    pub fn insert(&mut self, x0: i32, y0: i32, x1: i32, y1: i32, id: i32);
    pub fn remove(&mut self, x0: i32, y0: i32, x1: i32, y1: i32, id: i32) -> bool;
    pub fn search(&self, x0: i32, y0: i32, x1: i32, y1: i32, out_ids: &mut [i32]) -> usize;
    pub fn nearest(&mut self, x: i32, y: i32, k: usize, out_ids: &mut [i32]) -> usize;
    pub fn len(&self) -> usize;
    pub fn height(&self) -> usize;
    pub fn node_count(&self) -> usize;
}
```

- Coordinates and ids are `i32`, always within the ranges of the
  specification (coordinates in `[0, 2^20)`, ids in `[0, 2^31)`).
- `search` returns the total number of matches and writes the ids of the
  first `min(total, out_ids.len())` it finds to `out_ids`: the cap is
  `out_ids.len()`, which may be 0.
- `nearest` writes `min(k, len())` ids to `out_ids`, which holds at least `k`
  elements, and returns how many it wrote. It takes `&mut self` so that it
  may keep scratch space in the tree.
- Dropping the tree must release all memory. The driver never clones a tree.
- `HashMap`, `BTreeMap`, `HashSet` and the other `std::collections` maps and
  sets must not hold the entries or nodes (`Vec`s used as node storage or
  pools are fine, and so is a `BinaryHeap` or `Vec` used as scratch inside
  one operation, such as the candidate queue of `nearest`).

Build and run commands used by the benchmark:

```
rustc --edition 2024 -C opt-level=3 -C target-cpu=native -C codegen-units=1 -o driver driver.rs
./driver <case> <n> <reps> <warmup>
```
