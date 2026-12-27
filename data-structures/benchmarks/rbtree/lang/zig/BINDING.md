# Zig binding

Write `rbtree.zig` (standard library only). The driver does
`const RBTree = @import("rbtree.zig").RBTree;`. You may add more `.zig` files
and import them from `rbtree.zig`.

```zig
const std = @import("std");

pub const RBTree = struct {
    pub fn init(allocator: std.mem.Allocator) RBTree;
    pub fn deinit(self: *RBTree) void;

    pub fn insert(self: *RBTree, key: i64, value: i64) std.mem.Allocator.Error!bool;
    pub fn get(self: *const RBTree, key: i64) ?i64;
    pub fn remove(self: *RBTree, key: i64) bool;
    pub fn range(self: *const RBTree, lo: i64, hi: i64, out_keys: []i64, out_vals: []i64) usize;
    pub fn len(self: *const RBTree) usize;
    pub fn height(self: *const RBTree) usize;
};
```

- All node memory must come from the allocator passed to `init` (the driver
  passes `std.heap.c_allocator`) and be released by `deinit`.
- `range`: `out_keys` and `out_vals` have the same length, which is the
  `limit`. Write the i-th matching entry to `out_keys[i]` and `out_vals[i]`
  and return the number of entries written.

Build and run commands used by the benchmark:

```
zig build-exe driver.zig -O ReleaseFast -lc -femit-bin=driver
./driver <case> <n> <reps> <warmup>
```

Check the installed Zig version with `zig version` before you start: the
standard library changes between releases, and its source is on this machine
(`zig env` prints the `lib_dir`).
