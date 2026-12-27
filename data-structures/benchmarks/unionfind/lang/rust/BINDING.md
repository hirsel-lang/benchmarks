# Rust binding

Write `unionfind.rs` (edition 2024, standard library only, no Cargo). The
driver is the crate root and declares `mod unionfind;`, then uses
`unionfind::UnionFind`. Any further `.rs` files you add must be declared from
`unionfind.rs` (for example `#[path = "forest.rs"] mod forest;`).

```rust
pub struct UnionFind { /* ... */ }

impl UnionFind {
    pub fn new(n: u32) -> UnionFind;        // new(n): elements 0 .. n-1, n may be 0
    pub fn find(&mut self, x: u32) -> u32;
    pub fn union(&mut self, a: u32, b: u32) -> bool;
    pub fn connected(&mut self, a: u32, b: u32) -> bool;
    pub fn set_size(&mut self, x: u32) -> u32;
    pub fn sets(&self) -> u32;
    pub fn len(&self) -> u32;
    pub fn parent(&self, x: u32) -> u32;
}
```

- Elements and counts are `u32`; `n` is less than 2^31.
- `union` is the specification's `union`. It is only a contextual keyword in
  Rust, so a method of that name is legal (like `HashSet::union`).
- `find`, `union`, `connected` and `set_size` may shorten paths, so they take
  `&mut self`; `parent` must not change anything.
- Dropping the structure must release all memory. The driver never clones a
  structure.
- No crate or standard-library type may hold the sets or their members
  (`HashMap`, `HashSet`, `BTreeMap`, per-set `Vec`s, and the like); a small
  constant number of flat arrays (`Vec<u32>`, `Box<[u32]>`, ...) of `n`
  entries each is what the structure is made of.

Build and run commands used by the benchmark:

```
rustc --edition 2024 -C opt-level=3 -C target-cpu=native -C codegen-units=1 -o driver driver.rs
./driver <case> <n> <reps> <warmup>
```
