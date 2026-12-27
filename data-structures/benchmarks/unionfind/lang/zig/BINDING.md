# Zig binding

Write `unionfind.zig` (standard library only). The driver does
`const UnionFind = @import("unionfind.zig").UnionFind;`. You may add more
`.zig` files and import them from `unionfind.zig`.

```zig
const std = @import("std");

pub const UnionFind = struct {
    pub fn init(allocator: std.mem.Allocator, n: u32) std.mem.Allocator.Error!UnionFind;
    pub fn deinit(self: *UnionFind) void;

    pub fn find(self: *UnionFind, x: u32) u32;
    pub fn unite(self: *UnionFind, a: u32, b: u32) bool;
    pub fn connected(self: *UnionFind, a: u32, b: u32) bool;
    pub fn setSize(self: *UnionFind, x: u32) u32;
    pub fn sets(self: *const UnionFind) u32;
    pub fn len(self: *const UnionFind) u32;
    pub fn parent(self: *const UnionFind, x: u32) u32;
};
```

- `init` is the specification's `new(n)`: elements `0 .. n-1`, and `n` may
  be 0. Elements and counts are `u32`; `n` is less than 2^31.
- `unite` is the specification's `union` (`union` is a Zig keyword).
  `setSize` is `set_size`.
- `find`, `unite`, `connected` and `setSize` may shorten paths, so they take
  `*UnionFind`; `parent` must not change anything.
- All memory must come from the allocator passed to `init` (the driver
  passes `std.heap.c_allocator`) and be released by `deinit`. `init` may fail
  only with `OutOfMemory`; the operations cannot fail (nothing is allocated
  after `init`). The driver never copies a structure.

Build and run commands used by the benchmark:

```
zig build-exe driver.zig -O ReleaseFast -lc -femit-bin=driver
./driver <case> <n> <reps> <warmup>
```

Check the installed Zig version with `zig version` before you start: the
standard library changes between releases, and its source is on this machine
(`zig env` prints the `lib_dir`).
