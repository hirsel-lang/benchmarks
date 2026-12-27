# Rust binding

Write `dlist.rs` (edition 2024, standard library only, no Cargo). The driver
is the crate root and declares `mod dlist;`, then uses `dlist::DList`. Any
further `.rs` files you add must be declared from `dlist.rs`
(for example `#[path = "pool.rs"] mod pool;`).

```rust
pub struct DList { /* ... */ }

impl DList {
    pub fn new() -> DList;
    pub fn push_front(&mut self, value: i64) -> u64;
    pub fn push_back(&mut self, value: i64) -> u64;
    pub fn insert_before(&mut self, node: u64, value: i64) -> u64;
    pub fn insert_after(&mut self, node: u64, value: i64) -> u64;
    pub fn remove(&mut self, node: u64) -> i64;
    pub fn pop_front(&mut self) -> Option<i64>;
    pub fn pop_back(&mut self) -> Option<i64>;
    pub fn move_to_front(&mut self, node: u64);
    pub fn front(&self) -> u64;            // 0 if the list is empty
    pub fn back(&self) -> u64;             // 0 if the list is empty
    pub fn next(&self, node: u64) -> u64;  // 0 if node is the last
    pub fn prev(&self, node: u64) -> u64;  // 0 if node is the first
    pub fn get(&self, node: u64) -> i64;
    pub fn len(&self) -> usize;
}
```

- Handles are `u64`; `0` is never a handle.
- Dropping the list must release all memory.
- `std::collections::LinkedList` and `std::collections::VecDeque` must not be
  used.

Build and run commands used by the benchmark:

```
rustc --edition 2024 -C opt-level=3 -C target-cpu=native -C codegen-units=1 -o driver driver.rs
./driver <case> <n> <reps> <warmup>
```
