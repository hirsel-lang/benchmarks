// Doubly linked list benchmark driver (Zig). This is a line-for-line port of
// the canonical driver, lang/cpp/driver.cpp, and must produce identical
// "checksum" and "verify" values for a correct list. Targets Zig 0.17.0 (uses
// the `std.process.Init` main signature and the `std.Io` interface for the
// clock and stdout/stderr).
//
// usage: driver <case|all> <n> <reps> <warmup>
//
// For each repetition of each case, prints one JSON line:
//   {"case":"traverse","n":1000,"rep":0,"warmup":true,"ops":2000,
//    "ns":12345,"checksum":"...","verify":"..."}
//
// Each repetition has three parts:
//   setup   (untimed)  build the workload arrays and, if needed, the list
//   timed   (timed)    a tight loop of list operations; results are summed
//                      into "checksum" (wrapping u64 arithmetic). A few cases
//                      run it in several rounds and add the times up; the
//                      work between rounds is untimed
//   verify  (untimed)  walk the list; results are hashed into "verify"
//
// Handles are opaque to the driver: it stores them, passes them back, and
// compares them with each other and with 0. They never enter a checksum.

const std = @import("std");
const DList = @import("dlist.zig").DList;

const Io = std.Io;

const I64_MIN: i64 = std.math.minInt(i64);
const I64_MAX: i64 = std.math.maxInt(i64);

// All driver-side allocations, and the list's, use the C allocator (libc is
// linked), matching malloc/new in the C++ driver.
const alloc = std.heap.c_allocator;

// The process Io instance (set once in main); used for the clock and output.
var g_io: Io = undefined;

// ---------------------------------------------------------------- helpers

inline fn asU(x: i64) u64 {
    return @bitCast(x);
}
inline fn asI(x: u64) i64 {
    return @bitCast(x);
}

// splitmix64 finalizer: a bijection on 64-bit integers.
inline fn mix64(x0: u64) u64 {
    var x = x0 +% 0x9E3779B97F4A7C15;
    x = (x ^ (x >> 30)) *% 0xBF58476D1CE4E5B9;
    x = (x ^ (x >> 27)) *% 0x94D049BB133111EB;
    return x ^ (x >> 31);
}

// The j-th pseudo-random number of stream `salt`.
inline fn rnd(salt: u64, j: u64) u64 {
    return mix64(mix64(salt) +% j);
}

// Order-sensitive hash step (FNV-1a over 64-bit words).
const FOLD_INIT: u64 = 0xCBF29CE484222325;
inline fn fold(h: *u64, x: u64) void {
    h.* = (h.* ^ x) *% 0x100000001B3;
}

// Monotonic clock. On macOS `.awake` is CLOCK_UPTIME_RAW, the same clock
// libc++'s std::chrono::steady_clock uses; on Linux it is CLOCK_MONOTONIC.
inline fn now_ns() u64 {
    const ts = Io.Clock.awake.now(g_io);
    return @intCast(ts.nanoseconds);
}

fn fail(case_name: []const u8, n: u64, comptime fmt: []const u8, args: anytype) noreturn {
    var buf: [512]u8 = undefined;
    var w = Io.File.stderr().writerStreaming(g_io, &buf);
    w.interface.print("FAIL {s} n={d}: " ++ fmt ++ "\n", .{ case_name, n } ++ args) catch {};
    w.interface.flush() catch {};
    std.process.exit(1);
}

// Operations that add a node return an error union; the C++ driver would
// throw std::bad_alloc.
fn oom() noreturn {
    @branchHint(.cold);
    @panic("out of memory");
}

// Driver-side array allocation (untimed).
fn newSlice(comptime T: type, n: usize) []T {
    return alloc.alloc(T, n) catch oom();
}

// The value of the i-th element a case creates.
inline fn val_at(i: u64) i64 {
    return asI(mix64(i ^ 0x5A5A5A5A5A5A5A5A));
}

// Hash the observable state of the list: its length, every value from front
// to back and from back to front, then the results of a few operations at
// both ends. Every link is checked against its neighbour's. The list is left
// as it was found.
fn verify_full(case_name: []const u8, n: u64, l: *DList) u64 {
    var h: u64 = FOLD_INIT;
    const len: u64 = l.len();
    fold(&h, len);

    var count: u64 = 0;
    var before: u64 = 0;
    var x: u64 = l.front();
    while (x != 0) : (x = l.next(x)) {
        if (count == len) fail(case_name, n, "walking next() from front() visits more than len() nodes", .{});
        if (l.prev(x) != before) {
            fail(case_name, n, "prev() of the node at position {d} is not the node before it", .{count});
        }
        fold(&h, asU(l.get(x)));
        before = x;
        count += 1;
    }
    if (count != len) {
        fail(case_name, n, "walking next() from front() visits {d} nodes, but len() = {d}", .{ count, len });
    }
    if (l.back() != before) fail(case_name, n, "back() is not the last node reached by next()", .{});

    var after: u64 = 0;
    count = 0;
    x = l.back();
    while (x != 0) : (x = l.prev(x)) {
        if (count == len) fail(case_name, n, "walking prev() from back() visits more than len() nodes", .{});
        if (l.next(x) != after) {
            fail(case_name, n, "next() of the node {d} places from the back is not the node after it", .{count});
        }
        fold(&h, asU(l.get(x)));
        after = x;
        count += 1;
    }
    if (count != len) {
        fail(case_name, n, "walking prev() from back() visits {d} nodes, but len() = {d}", .{ count, len });
    }
    if (l.front() != after) fail(case_name, n, "front() is not the last node reached by prev()", .{});

    // Operations at both ends, undone again.
    const a = l.pushFront(I64_MIN) catch oom();
    const b = l.pushBack(I64_MAX) catch oom();
    fold(&h, asU(l.get(l.front())));
    fold(&h, asU(l.get(l.back())));
    const c = l.insertAfter(a, 7) catch oom();
    const d = l.insertBefore(b, -7) catch oom();
    fold(&h, l.len());
    fold(&h, asU(l.get(l.next(a))));
    fold(&h, asU(l.get(l.prev(b))));
    fold(&h, if (l.next(a) == c) 1 else 0);
    fold(&h, if (l.prev(b) == d) 1 else 0);
    l.moveToFront(d);
    fold(&h, if (l.front() == d) 1 else 0);
    fold(&h, if (l.next(d) == a) 1 else 0);
    fold(&h, if (l.prev(a) == d) 1 else 0);
    l.moveToFront(d); // already the first: nothing changes
    fold(&h, asU(l.get(l.front())));
    fold(&h, if (l.prev(l.front()) == 0) 1 else 0);
    fold(&h, if (l.next(l.back()) == 0) 1 else 0);
    fold(&h, l.len());
    fold(&h, asU(l.remove(c)));
    fold(&h, asU(l.remove(a)));
    var v: ?i64 = l.popFront(); // d
    fold(&h, if (v != null) 1 else 0);
    fold(&h, asU(v.?));
    v = l.popBack(); // b
    fold(&h, if (v != null) 1 else 0);
    fold(&h, asU(v.?));
    fold(&h, l.len());
    if (len == 0) {
        v = l.popFront();
        fold(&h, if (v != null) 1 else 0);
        v = l.popBack();
        fold(&h, if (v != null) 1 else 0);
        fold(&h, if (l.front() == 0) 1 else 0);
        fold(&h, if (l.back() == 0) 1 else 0);
    }
    return h;
}

// Append val_at(0..n) in order, keeping the handles (untimed setup). With a
// pool or a bump allocator the nodes end up in memory in list order.
fn build_sequential(l: *DList, hs: []u64, n: u64) void {
    for (0..n) |i| hs[i] = l.pushBack(val_at(i)) catch oom();
}

// Where the j-th element of a scattered list goes: next to a random earlier
// element (`at` is that element's number, `side` says before or after).
fn scatter_plan(at: []u64, side: []u8, n: u64) void {
    at[0] = 0;
    side[0] = 0;
    for (1..n) |j| {
        const r = rnd(1, j);
        at[j] = (r >> 1) % j;
        side[j] = @truncate(r & 1);
    }
}

// Build a list of n elements in which every element is inserted next to a
// random earlier one (untimed setup). The order of the list is then
// unrelated to the order in which the nodes were created.
fn build_scattered(l: *DList, hs: []u64, n: u64) void {
    const at = newSlice(u64, n);
    defer alloc.free(at);
    const side = newSlice(u8, n);
    defer alloc.free(side);
    scatter_plan(at, side, n);
    hs[0] = l.pushBack(val_at(0)) catch oom();
    for (1..n) |j| {
        hs[j] = (if (side[j] != 0) l.insertAfter(hs[at[j]], val_at(j)) else l.insertBefore(hs[at[j]], val_at(j))) catch oom();
    }
}

const Result = struct {
    ops: u64,
    ns: u64,
    checksum: u64,
    verify: u64,
};

// ------------------------------------------------------------------ cases

// push_back: 20 rounds of n appends to an empty list. Each round builds
// a new list; the previous one is destroyed outside the timed region.
fn case_push_back(name: []const u8, n: u64) Result {
    const rounds: u64 = 20;
    const vs = newSlice(i64, n);
    defer alloc.free(vs);
    const hs = newSlice(u64, n);
    defer alloc.free(hs);
    for (0..n) |i| vs[i] = val_at(i);
    var acc: u64 = 0;
    var ns: u64 = 0;
    var h: u64 = FOLD_INIT;
    for (0..rounds) |round| {
        var l = DList.init(alloc);
        defer l.deinit();
        const t0 = now_ns();
        for (0..n) |i| {
            hs[i] = l.pushBack(vs[i]) catch oom();
        }
        ns += now_ns() - t0;
        acc +%= l.len();
        fold(&h, asU(l.get(hs[n / 2])));
        if (round + 1 == rounds) fold(&h, verify_full(name, n, &l));
    }
    return .{ .ops = rounds * n, .ns = ns, .checksum = acc, .verify = h };
}

// insert_random: 4 rounds that each build a list of n elements by inserting
// every element immediately before or after a random element that is
// already in the list. Each round builds a new list.
fn case_insert_random(name: []const u8, n: u64) Result {
    const rounds: u64 = 4;
    const at = newSlice(u64, n);
    defer alloc.free(at);
    const hs = newSlice(u64, n);
    defer alloc.free(hs);
    const side = newSlice(u8, n);
    defer alloc.free(side);
    const vs = newSlice(i64, n);
    defer alloc.free(vs);
    scatter_plan(at, side, n);
    for (0..n) |i| vs[i] = val_at(i);
    var acc: u64 = 0;
    var ns: u64 = 0;
    var h: u64 = FOLD_INIT;
    for (0..rounds) |round| {
        var l = DList.init(alloc);
        defer l.deinit();
        hs[0] = l.pushBack(vs[0]) catch oom();
        const t0 = now_ns();
        for (1..n) |j| {
            hs[j] = (if (side[j] != 0) l.insertAfter(hs[at[j]], vs[j]) else l.insertBefore(hs[at[j]], vs[j])) catch oom();
        }
        ns += now_ns() - t0;
        acc +%= l.len();
        if (round + 1 == rounds) fold(&h, verify_full(name, n, &l));
    }
    return .{ .ops = rounds * n, .ns = ns, .checksum = acc, .verify = h };
}

// traverse:            walk a scattered list front to back and back to
//                      front, reading every value.
// traverse_sequential: the same on a list built by appending, 24 times over.
fn case_traverse(name: []const u8, n: u64, scattered: bool) Result {
    const passes: u64 = if (scattered) 1 else 24;
    var l = DList.init(alloc);
    defer l.deinit();
    const hs = newSlice(u64, n);
    defer alloc.free(hs);
    if (scattered) {
        build_scattered(&l, hs, n);
    } else {
        build_sequential(&l, hs, n);
    }
    var acc: u64 = 0;
    const t0 = now_ns();
    for (0..passes) |_| {
        var x: u64 = l.front();
        while (x != 0) : (x = l.next(x)) {
            acc +%= asU(l.get(x));
        }
        x = l.back();
        while (x != 0) : (x = l.prev(x)) {
            acc +%= asU(l.get(x)) ^ 1;
        }
    }
    const ns = now_ns() - t0;
    return .{ .ops = passes * 2 * n, .ns = ns, .checksum = acc, .verify = verify_full(name, n, &l) };
}

// remove_random: 6 rounds that each remove all n elements of a list in
// random order, leaving an empty list that must still be usable. Each round
// starts from a newly built list (untimed).
fn case_remove_random(name: []const u8, n: u64) Result {
    const rounds: u64 = 6;
    const hs = newSlice(u64, n);
    defer alloc.free(hs);
    const d = newSlice(u64, n);
    defer alloc.free(d);
    const order = newSlice(u64, n);
    defer alloc.free(order);
    for (0..n) |j| order[j] = j;
    var j: u64 = n - 1;
    while (j > 0) : (j -= 1) { // a random permutation (Fisher-Yates)
        std.mem.swap(u64, &order[j], &order[rnd(2, j) % (j + 1)]);
    }
    var acc: u64 = 0;
    var ns: u64 = 0;
    var h: u64 = FOLD_INIT;
    for (0..rounds) |round| {
        var l = DList.init(alloc);
        defer l.deinit();
        build_sequential(&l, hs, n);
        for (0..n) |k| d[k] = hs[order[k]];
        const t0 = now_ns();
        for (0..n) |k| {
            acc +%= asU(l.remove(d[k])) ^ k;
        }
        ns += now_ns() - t0;
        if (round + 1 == rounds) {
            fold(&h, verify_full(name, n, &l));
            const again: u64 = @min(n, 100); // an emptied list must be usable again
            for (0..again) |i| {
                _ = (if ((i & 1) != 0) l.pushFront(val_at(i)) else l.pushBack(val_at(i))) catch oom();
            }
            fold(&h, verify_full(name, n, &l));
        }
    }
    return .{ .ops = rounds * n, .ns = ns, .checksum = acc, .verify = h };
}

// move_to_front: 6n times (6 passes over n random picks), move a random
// element to the front of a scattered list of n elements. This is what a
// least-recently-used cache does on every access.
fn case_move_to_front(name: []const u8, n: u64) Result {
    const passes: u64 = 6;
    var l = DList.init(alloc);
    defer l.deinit();
    const hs = newSlice(u64, n);
    defer alloc.free(hs);
    const q = newSlice(u64, n);
    defer alloc.free(q);
    build_scattered(&l, hs, n);
    for (0..n) |j| q[j] = hs[rnd(3, j) % n];
    const t0 = now_ns();
    for (0..passes) |_| {
        for (0..n) |j| {
            l.moveToFront(q[j]);
        }
    }
    const ns = now_ns() - t0;
    var acc: u64 = 0; // the checksum looks at the first elements afterwards
    var i: u64 = 0;
    var x: u64 = l.front();
    while (x != 0 and i < 1000) : ({
        x = l.next(x);
        i += 1;
    }) {
        acc +%= asU(l.get(x)) ^ i;
    }
    return .{ .ops = passes * n, .ns = ns, .checksum = acc, .verify = verify_full(name, n, &l) };
}

// queue: a first-in, first-out queue holding n / 8 elements: 16n times,
// append one element and remove the first.
fn case_queue(name: []const u8, n: u64) Result {
    const passes: u64 = 16;
    const held: u64 = @max(1, n / 8);
    const vs = newSlice(i64, n);
    defer alloc.free(vs);
    for (0..n) |i| vs[i] = val_at(n + i);
    var l = DList.init(alloc);
    defer l.deinit();
    for (0..held) |i| _ = l.pushBack(val_at(i)) catch oom();
    var acc: u64 = 0;
    const t0 = now_ns();
    for (0..passes) |_| {
        for (0..n) |i| {
            _ = l.pushBack(vs[i]) catch oom();
            acc +%= asU(l.popFront().?) ^ i;
        }
    }
    const ns = now_ns() - t0;
    return .{ .ops = passes * 2 * n, .ns = ns, .checksum = acc, .verify = verify_full(name, n, &l) };
}

// josephus: 6 rounds of the Josephus problem: walk round and round a
// list of n elements, removing every third one, until none is left. Each
// round starts from a newly built list (untimed).
fn case_josephus(name: []const u8, n: u64) Result {
    const rounds: u64 = 6;
    const hs = newSlice(u64, n);
    defer alloc.free(hs);
    var acc: u64 = 0;
    var ns: u64 = 0;
    var h: u64 = FOLD_INIT;
    for (0..rounds) |round| {
        var l = DList.init(alloc);
        defer l.deinit();
        build_sequential(&l, hs, n);
        const t0 = now_ns();
        var x: u64 = l.front();
        for (0..n) |i| {
            for (0..2) |_| { // skip two, wrapping around
                x = l.next(x);
                if (x == 0) x = l.front();
            }
            const nx = l.next(x);
            acc +%= asU(l.remove(x)) ^ i;
            x = if (nx != 0) nx else l.front();
        }
        ns += now_ns() - t0;
        if (round + 1 == rounds) fold(&h, verify_full(name, n, &l));
    }
    return .{ .ops = rounds * n, .ns = ns, .checksum = acc, .verify = h };
}

// deque: 8 rounds that each add n elements, alternately at the back
// and at the front of an empty list, then remove them all, alternately from
// the front and from the back.
fn case_deque(name: []const u8, n: u64) Result {
    const rounds: u64 = 8;
    const vs = newSlice(i64, n);
    defer alloc.free(vs);
    for (0..n) |i| vs[i] = val_at(i);
    var acc: u64 = 0;
    var ns: u64 = 0;
    var h: u64 = FOLD_INIT;
    for (0..rounds) |round| {
        var l = DList.init(alloc);
        defer l.deinit();
        const t0 = now_ns();
        for (0..n) |i| {
            _ = (if ((i & 1) != 0) l.pushFront(vs[i]) else l.pushBack(vs[i])) catch oom();
        }
        for (0..n) |i| {
            const v = if ((i & 1) != 0) l.popBack() else l.popFront();
            acc +%= asU(v.?) ^ i;
        }
        ns += now_ns() - t0;
        if (round + 1 == rounds) fold(&h, verify_full(name, n, &l));
    }
    return .{ .ops = rounds * 2 * n, .ns = ns, .checksum = acc, .verify = h };
}

const OP_AFTER: u8 = 0;
const OP_BEFORE: u8 = 1;
const OP_REMOVE: u8 = 2;
const OP_GET: u8 = 3;
const OP_MOVE: u8 = 4;

// mixed: a stream of 3n operations on random elements of a list of n
// elements: 30% insertAfter, 10% insertBefore, 30% remove, 20% get, 10%
// moveToFront. The driver keeps the handles of all live elements in an
// array; `at` says which of them an operation works on.
fn case_mixed(name: []const u8, n: u64) Result {
    const count: u64 = 3 * n;
    const hs = newSlice(u64, n + count);
    defer alloc.free(hs);
    const op = newSlice(u8, count);
    defer alloc.free(op);
    const at = newSlice(u64, count);
    defer alloc.free(at);
    const vs = newSlice(i64, count);
    defer alloc.free(vs);
    var live: u64 = n;
    for (0..count) |j| {
        const r = rnd(9, j);
        const p = r % 100;
        at[j] = (r >> 8) % live;
        vs[j] = asI(mix64(r));
        if (p < 30) {
            op[j] = OP_AFTER;
            live += 1;
        } else if (p < 40) {
            op[j] = OP_BEFORE;
            live += 1;
        } else if (p < 70 and live > 1) {
            op[j] = OP_REMOVE;
            live -= 1;
        } else if (p < 90) {
            op[j] = OP_GET;
        } else {
            op[j] = OP_MOVE;
        }
    }
    var l = DList.init(alloc);
    defer l.deinit();
    build_sequential(&l, hs, n);
    live = n;
    var acc: u64 = 0;
    const t0 = now_ns();
    for (0..count) |j| {
        const x = hs[at[j]];
        switch (op[j]) {
            OP_AFTER => {
                hs[live] = l.insertAfter(x, vs[j]) catch oom();
                live += 1;
            },
            OP_BEFORE => {
                hs[live] = l.insertBefore(x, vs[j]) catch oom();
                live += 1;
            },
            OP_REMOVE => {
                acc +%= asU(l.remove(x)) ^ j;
                live -= 1;
                hs[at[j]] = hs[live];
            },
            OP_GET => {
                acc +%= asU(l.get(x)) ^ j;
            },
            else => l.moveToFront(x),
        }
    }
    const ns = now_ns() - t0;
    acc +%= l.len();
    return .{ .ops = count, .ns = ns, .checksum = acc, .verify = verify_full(name, n, &l) };
}

// ------------------------------------------------------------------- main

const CASES = [_][]const u8{
    "push_back",     "insert_random", "traverse", "traverse_sequential", "remove_random",
    "move_to_front", "queue",         "josephus", "deque",               "mixed",
};

fn run_case(name: []const u8, n: u64) Result {
    const eq = std.mem.eql;
    if (eq(u8, name, "push_back")) return case_push_back(name, n);
    if (eq(u8, name, "insert_random")) return case_insert_random(name, n);
    if (eq(u8, name, "traverse")) return case_traverse(name, n, true);
    if (eq(u8, name, "traverse_sequential")) return case_traverse(name, n, false);
    if (eq(u8, name, "remove_random")) return case_remove_random(name, n);
    if (eq(u8, name, "move_to_front")) return case_move_to_front(name, n);
    if (eq(u8, name, "queue")) return case_queue(name, n);
    if (eq(u8, name, "josephus")) return case_josephus(name, n);
    if (eq(u8, name, "deque")) return case_deque(name, n);
    if (eq(u8, name, "mixed")) return case_mixed(name, n);
    die(2, "unknown case: {s}\n", .{name});
}

fn die(code: u8, comptime fmt: []const u8, args: anytype) noreturn {
    var buf: [512]u8 = undefined;
    var w = Io.File.stderr().writerStreaming(g_io, &buf);
    w.interface.print(fmt, args) catch {};
    w.interface.flush() catch {};
    std.process.exit(code);
}

// Like strtoull(s, nullptr, 10): leading decimal digits, 0 if none.
fn parseU64(s: []const u8) u64 {
    var v: u64 = 0;
    for (s) |ch| {
        if (ch < '0' or ch > '9') break;
        v = v *% 10 +% (ch - '0');
    }
    return v;
}

pub fn main(init: std.process.Init) void {
    g_io = init.io;
    const argv = init.minimal.args.toSlice(alloc) catch oom();
    if (argv.len != 5) {
        die(2, "usage: {s} <case|all> <n> <reps> <warmup>\n", .{if (argv.len > 0) argv[0] else "driver"});
    }
    const which: []const u8 = argv[1];
    const n = parseU64(argv[2]);
    const reps = parseU64(argv[3]);
    const warmup = parseU64(argv[4]);
    if (n < 1) die(2, "n must be at least 1\n", .{});

    var out_buf: [512]u8 = undefined;
    var out = Io.File.stdout().writerStreaming(g_io, &out_buf);
    const w = &out.interface;

    for (CASES) |name| {
        if (!std.mem.eql(u8, which, "all") and !std.mem.eql(u8, which, name)) continue;
        var rep: u64 = 0;
        while (rep < warmup + reps) : (rep += 1) {
            const r = run_case(name, n);
            w.print(
                "{{\"case\":\"{s}\",\"n\":{d},\"rep\":{d},\"warmup\":{s},\"ops\":{d}," ++
                    "\"ns\":{d},\"checksum\":\"{d}\",\"verify\":\"{d}\"}}\n",
                .{ name, n, rep, if (rep < warmup) "true" else "false", r.ops, r.ns, r.checksum, r.verify },
            ) catch std.process.exit(1);
            w.flush() catch std.process.exit(1);
        }
    }
}
