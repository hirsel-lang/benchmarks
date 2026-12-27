# Rust binding

Write `radix.rs` (edition 2024, standard library only, no Cargo). The driver
is the crate root and declares `mod radix;`, then uses `radix::RadixTree`.
Any further `.rs` files you add must be declared from `radix.rs`
(for example `#[path = "node.rs"] mod node;`).

```rust
pub struct RadixTree { /* ... */ }

impl RadixTree {
    pub fn new() -> Self;
    pub fn insert(&mut self, key: &[u8], value: i64) -> bool;
    pub fn get(&self, key: &[u8]) -> Option<i64>;
    pub fn remove(&mut self, key: &[u8]) -> bool;
    pub fn longest_prefix(&self, key: &[u8]) -> Option<(usize, i64)>;   // (length, value)
    pub fn prefix_count(&self, prefix: &[u8]) -> usize;
    pub fn prefix_values(&self, prefix: &[u8], out_values: &mut [i64]) -> usize;
    pub fn len(&self) -> usize;
    pub fn node_count(&self) -> usize;
    pub fn height(&self) -> usize;
}
```

- A key or prefix is a `&[u8]` into a buffer that belongs to the driver (all
  of a workload's keys sit in one contiguous buffer). It is valid only during
  the call, at most 255 bytes long, and may be empty. Copy what you keep.
- `longest_prefix` returns the length in bytes of the longest stored key
  that is a prefix of `key`, and its value.
- `prefix_values`: the length of `out_values` is the `limit` (it may be 0).
  Write the i-th value, in key order, to `out_values[i]` and return the
  number written.
- Dropping the tree must release all memory. The driver never clones a tree.
- `HashMap`, `BTreeMap`, `HashSet`, `BTreeSet` and the other
  `std::collections` maps and sets must not be used, not even for the
  children of a node, and neither may a library sort (`sort`,
  `sort_unstable`, ...). `Vec`s used as arrays are fine, and so is searching
  an array for a byte or a value (`iter().position`, `binary_search`, ...).

Build and run commands used by the benchmark:

```
rustc --edition 2024 -C opt-level=3 -C target-cpu=native -C codegen-units=1 -o driver driver.rs
./driver <case> <n> <reps> <warmup>
```
