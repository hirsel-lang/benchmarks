# Zig binding

Write `hashmap.zig` (standard library only). The driver does
`const HashMap = @import("hashmap.zig").HashMap;`. You may add more `.zig`
files and import them from `hashmap.zig`.

```zig
const std = @import("std");

pub const HashMap = struct {
    pub fn init(allocator: std.mem.Allocator) HashMap;
    pub fn deinit(self: *HashMap) void;

    pub fn insert(self: *HashMap, key: i64, value: i64) std.mem.Allocator.Error!bool;
    pub fn get(self: *const HashMap, key: i64) ?i64;
    pub fn remove(self: *HashMap, key: i64) bool;
    pub fn scan(self: *const HashMap, out_keys: []i64, out_vals: []i64) usize;
    pub fn len(self: *const HashMap) usize;
    pub fn capacity(self: *const HashMap) usize;
};
```

- All table memory must come from the allocator passed to `init` (the driver
  passes `std.heap.c_allocator`) and be released by `deinit`. `init` cannot
  fail, so a map that has never been inserted into may report capacity 16
  without having allocated yet.
- `scan`: write the i-th entry visited to `out_keys[i]` and `out_vals[i]` and
  return the number of entries written, which is `len()`. Both slices hold at
  least that many elements.
- `std.HashMap`, `std.AutoHashMap` and their relatives must not be used.

Build and run commands used by the benchmark:

```
zig build-exe driver.zig -O ReleaseFast -lc -femit-bin=driver
./driver <case> <n> <reps> <warmup>
```

Check the installed Zig version with `zig version` before you start: the
standard library changes between releases, and its source is on this machine
(`zig env` prints the `lib_dir`).
