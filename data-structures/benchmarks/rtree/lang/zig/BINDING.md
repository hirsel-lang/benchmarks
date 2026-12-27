# Zig binding

Write `rtree.zig` (standard library only). The driver does
`const RTree = @import("rtree.zig").RTree;`. You may add more `.zig` files
and import them from `rtree.zig`.

```zig
const std = @import("std");

pub const RTree = struct {
    pub fn init(allocator: std.mem.Allocator) RTree;
    pub fn deinit(self: *RTree) void;

    pub fn insert(self: *RTree, x0: i32, y0: i32, x1: i32, y1: i32, id: i32) std.mem.Allocator.Error!void;
    pub fn remove(self: *RTree, x0: i32, y0: i32, x1: i32, y1: i32, id: i32) std.mem.Allocator.Error!bool;
    pub fn search(self: *const RTree, x0: i32, y0: i32, x1: i32, y1: i32, out_ids: []i32) usize;
    pub fn nearest(self: *RTree, x: i32, y: i32, k: usize, out_ids: []i32) std.mem.Allocator.Error!usize;
    pub fn len(self: *const RTree) usize;
    pub fn height(self: *const RTree) usize;
    pub fn nodeCount(self: *const RTree) usize;
};
```

- Coordinates and ids are `i32`, always within the ranges of the
  specification (coordinates in `[0, 2^20)`, ids in `[0, 2^31)`).
- `search` returns the total number of matches and writes the ids of the
  first `min(total, out_ids.len)` it finds to `out_ids` (the cap is
  `out_ids.len`, which may be 0).
- `nearest` writes `min(k, len())` ids to `out_ids` (`out_ids.len >= k`) and
  returns how many it wrote. It takes `*RTree` so that it may keep scratch
  space in the tree.
- `remove` returns an error union because reinserting the entries of
  condensed nodes may split nodes and allocate. `nodeCount` is the
  specification's `node_count`.
- All tree memory must come from the allocator passed to `init` (the driver
  passes `std.heap.c_allocator`) and be released by `deinit`. `init` cannot
  fail. The driver never copies a tree.
- Hash maps (`std.AutoHashMap`, `std.HashMap`, ...) and other associative
  containers must not hold the entries or nodes. `std.ArrayList` used as
  node storage or as a pool of nodes is fine, and so are `std.PriorityQueue`,
  a stack, or `std.mem.sort` used as scratch inside one operation.

Build and run commands used by the benchmark:

```
zig build-exe driver.zig -O ReleaseFast -lc -femit-bin=driver
./driver <case> <n> <reps> <warmup>
```

Check the installed Zig version with `zig version` before you start: the
standard library changes between releases, and its source is on this machine
(`zig env` prints the `lib_dir`).
