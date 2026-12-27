# Zig binding

Write `heap.zig` (standard library only). The driver imports `Heap` and
`Entry` from it (`@import("heap.zig").Heap`, `@import("heap.zig").Entry`). You may add more `.zig` files and
import them from `heap.zig`.

```zig
const std = @import("std");

pub const Entry = struct { key: i64, value: i64 };

pub const Heap = struct {
    pub fn init(allocator: std.mem.Allocator) Heap;
    pub fn build(allocator: std.mem.Allocator, keys: []const i64, values: []const i64) std.mem.Allocator.Error!Heap;
    pub fn deinit(self: *Heap) void;

    pub fn push(self: *Heap, key: i64, value: i64) std.mem.Allocator.Error!void;
    pub fn peek(self: *const Heap) ?Entry;
    pub fn pop(self: *Heap) ?Entry;
    pub fn replace(self: *Heap, key: i64, value: i64) std.mem.Allocator.Error!?Entry;
    pub fn pushPop(self: *Heap, key: i64, value: i64) Entry;
    pub fn len(self: *const Heap) usize;
    pub fn slot(self: *const Heap, i: usize) Entry;
};
```

- `build` is the specification's `build`: it creates a heap of the entries
  `(keys[i], values[i])`. `keys` and `values` have the same length, which
  may be 0. They belong to the caller and must not be modified or kept.
- `replace` returns `null` if the heap was empty (the entry is still added).
  `pushPop` is the specification's `push_pop`.
- `Entry` must have exactly the two fields shown, in that order.
- All heap memory must come from the allocator passed to `init` or `build`
  (the driver passes `std.heap.c_allocator`) and be released by `deinit`.
  `init` cannot fail. The driver never copies a heap.

Build and run commands used by the benchmark:

```
zig build-exe driver.zig -O ReleaseFast -lc -femit-bin=driver
./driver <case> <n> <reps> <warmup>
```

Check the installed Zig version with `zig version` before you start: the
standard library changes between releases, and its source is on this machine
(`zig env` prints the `lib_dir`).
