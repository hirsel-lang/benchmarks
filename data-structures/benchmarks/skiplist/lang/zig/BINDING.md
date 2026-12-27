# Zig binding

Write `skiplist.zig` (standard library only). The driver does
`const SkipList = @import("skiplist.zig").SkipList;`. You may add more
`.zig` files and import them from `skiplist.zig`.

```zig
const std = @import("std");

pub const SkipList = struct {
    pub fn init(allocator: std.mem.Allocator) SkipList;
    pub fn deinit(self: *SkipList) void;

    pub fn insert(self: *SkipList, key: i64, value: i64) std.mem.Allocator.Error!bool;
    pub fn get(self: *const SkipList, key: i64) ?i64;
    pub fn remove(self: *SkipList, key: i64) bool;
    pub fn range(self: *const SkipList, lo: i64, hi: i64, out_keys: []i64, out_vals: []i64) usize;
    pub fn len(self: *const SkipList) usize;
    pub fn height(self: *const SkipList) usize;
    pub fn levelCount(self: *const SkipList, level: usize) usize;
};
```

- All node memory must come from the allocator passed to `init` (the driver
  passes `std.heap.c_allocator`) and be released by `deinit`.
- `range`: `out_keys` and `out_vals` have the same length, which is the
  `limit`. Write the i-th matching entry to `out_keys[i]` and `out_vals[i]`
  and return the number of entries written.
- `levelCount` is the specification's `level_count`. It may be called with
  any `level` from 0 to `height()` inclusive, including levels at or above
  your maximum height; it returns 0 for any `level >= height()`.

Build and run commands used by the benchmark:

```
zig build-exe driver.zig -O ReleaseFast -lc -femit-bin=driver
./driver <case> <n> <reps> <warmup>
```

Check the installed Zig version with `zig version` before you start: the
standard library changes between releases, and its source is on this machine
(`zig env` prints the `lib_dir`).
