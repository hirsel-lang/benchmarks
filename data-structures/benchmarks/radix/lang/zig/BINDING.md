# Zig binding

Write `radix.zig` (standard library only). The driver imports `RadixTree`
and `Match` from it (`@import("radix.zig").RadixTree`,
`@import("radix.zig").Match`). You may add more `.zig` files and import them
from `radix.zig`.

```zig
const std = @import("std");

pub const Match = struct { length: usize, value: i64 };

pub const RadixTree = struct {
    pub fn init(allocator: std.mem.Allocator) RadixTree;
    pub fn deinit(self: *RadixTree) void;

    pub fn insert(self: *RadixTree, key: []const u8, value: i64) std.mem.Allocator.Error!bool;
    pub fn get(self: *const RadixTree, key: []const u8) ?i64;
    pub fn remove(self: *RadixTree, key: []const u8) std.mem.Allocator.Error!bool;
    pub fn longestPrefix(self: *const RadixTree, key: []const u8) ?Match;
    pub fn prefixCount(self: *const RadixTree, prefix: []const u8) usize;
    pub fn prefixValues(self: *const RadixTree, prefix: []const u8, out_values: []i64) usize;
    pub fn len(self: *const RadixTree) usize;
    pub fn nodeCount(self: *const RadixTree) usize;
    pub fn height(self: *const RadixTree) usize;
};
```

- A key or prefix is a `[]const u8` into a buffer that belongs to the driver
  (all of a workload's keys sit in one contiguous buffer). It is valid only
  during the call and at most 255 bytes long, and may be empty. Copy what
  you keep.
- `longestPrefix` is the specification's `longest_prefix`: it returns the
  length in bytes and the value of the longest stored key that is a prefix
  of `key`, or `null`. `prefixCount`, `prefixValues` and `nodeCount` are
  `prefix_count`, `prefix_values` and `node_count`.
- `prefixValues` writes the i-th value, in key order, to `out_values[i]` and
  returns the number written; `out_values.len` is the `limit` (it may be 0).
- `Match` must have exactly the two fields shown, in that order.
- `remove` returns an error union because merging two labels may need a new
  allocation for the concatenated label.
- All tree memory must come from the allocator passed to `init` (the driver
  passes `std.heap.c_allocator`) and be released by `deinit`. `init` cannot
  fail, so the root may be allocated lazily; `nodeCount()` is still 1 for an
  empty tree. The driver never copies a tree.
- Hash maps (`std.AutoHashMap`, `std.StringHashMap`, `std.HashMap`, ...) and
  other associative or sorted containers must not hold the children or the
  keys. `std.ArrayList` and plain slices are fine.

Build and run commands used by the benchmark:

```
zig build-exe driver.zig -O ReleaseFast -lc -femit-bin=driver
./driver <case> <n> <reps> <warmup>
```

Check the installed Zig version with `zig version` before you start: the
standard library changes between releases, and its source is on this machine
(`zig env` prints the `lib_dir`).
