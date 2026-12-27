# Rust binding

Write `heap.rs` (edition 2024, standard library only, no Cargo). The driver
is the crate root and declares `mod heap;`, then uses `heap::Heap`. Any
further `.rs` files you add must be declared from `heap.rs`
(for example `#[path = "sift.rs"] mod sift;`).

```rust
pub struct Heap { /* ... */ }

impl Heap {
    pub fn new() -> Heap;
    pub fn build(keys: &[i64], values: &[i64]) -> Heap;
    pub fn push(&mut self, key: i64, value: i64);
    pub fn peek(&self) -> Option<(i64, i64)>;
    pub fn pop(&mut self) -> Option<(i64, i64)>;
    pub fn replace(&mut self, key: i64, value: i64) -> Option<(i64, i64)>;
    pub fn push_pop(&mut self, key: i64, value: i64) -> (i64, i64);
    pub fn len(&self) -> usize;
    pub fn slot(&self, i: usize) -> (i64, i64);
}
```

- An entry is the tuple `(key, value)`.
- `build` is the specification's `build`: it creates a heap of the entries
  `(keys[i], values[i])`. The two slices have the same length, which may be
  0. They belong to the caller and must not be kept.
- `replace` returns `None` if the heap was empty (the entry is still added).
- Dropping the heap must release all memory.
- `std::collections::BinaryHeap` must not be used.

Build and run commands used by the benchmark:

```
rustc --edition 2024 -C opt-level=3 -C target-cpu=native -C codegen-units=1 -o driver driver.rs
./driver <case> <n> <reps> <warmup>
```
