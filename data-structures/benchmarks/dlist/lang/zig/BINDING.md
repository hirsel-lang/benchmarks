# Zig binding

Write `dlist.zig` (standard library only). The driver does
`const DList = @import("dlist.zig").DList;`. You may add more `.zig` files
and import them from `dlist.zig`.

```zig
const std = @import("std");

pub const DList = struct {
    pub fn init(allocator: std.mem.Allocator) DList;
    pub fn deinit(self: *DList) void;

    pub fn pushFront(self: *DList, value: i64) std.mem.Allocator.Error!u64;
    pub fn pushBack(self: *DList, value: i64) std.mem.Allocator.Error!u64;
    pub fn insertBefore(self: *DList, node: u64, value: i64) std.mem.Allocator.Error!u64;
    pub fn insertAfter(self: *DList, node: u64, value: i64) std.mem.Allocator.Error!u64;
    pub fn remove(self: *DList, node: u64) i64;
    pub fn popFront(self: *DList) ?i64;
    pub fn popBack(self: *DList) ?i64;
    pub fn moveToFront(self: *DList, node: u64) void;

    pub fn front(self: *const DList) u64;              // 0 if the list is empty
    pub fn back(self: *const DList) u64;               // 0 if the list is empty
    pub fn next(self: *const DList, node: u64) u64;    // 0 if node is the last
    pub fn prev(self: *const DList, node: u64) u64;    // 0 if node is the first
    pub fn get(self: *const DList, node: u64) i64;
    pub fn len(self: *const DList) usize;
};
```

- Handles are `u64`; `0` is never a handle. The functions are the
  specification's operations in camelCase (`pushFront` is `push_front`, and
  so on).
- All list memory must come from the allocator passed to `init` (the driver
  passes `std.heap.c_allocator`) and be released by `deinit`. `init` cannot
  fail. The driver never copies a list.

Build and run commands used by the benchmark:

```
zig build-exe driver.zig -O ReleaseFast -lc -femit-bin=driver
./driver <case> <n> <reps> <warmup>
```

Check the installed Zig version with `zig version` before you start: the
standard library changes between releases, and its source is on this machine
(`zig env` prints the `lib_dir`).
