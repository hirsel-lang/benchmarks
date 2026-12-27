// B-tree benchmark driver (Zig). This is a line-for-line port of the canonical
// driver, lang/cpp/driver.cpp, and must produce identical "checksum" and
// "verify" values for a correct B-tree. Targets Zig 0.17.0 (uses the
// `std.process.Init` main signature and the `std.Io` interface for the clock
// and stdout/stderr).
//
// usage: driver <case|all> <n> <reps> <warmup>
//
// For each repetition of each case, prints one JSON line:
//   {"case":"get_hit","n":1000,"rep":0,"warmup":true,"ops":1000,
//    "ns":12345,"checksum":"...","verify":"..."}
//
// Each repetition has three parts:
//   setup   (untimed)  build the workload arrays and, if needed, the tree
//   timed   (timed)    a tight loop of tree operations; results are summed
//                      into "checksum" (wrapping u64 arithmetic)
//   verify  (untimed)  inspect the tree; results are hashed into "verify"

const std = @import("std");
const BTree = @import("btree.zig").BTree;

const Io = std.Io;

const MIN_DEGREE: u64 = 16;
const I64_MIN: i64 = std.math.minInt(i64);
const I64_MAX: i64 = std.math.maxInt(i64);

// All driver-side allocations, and the tree's, use the C allocator (libc is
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

// The i-th workload key. Distinct i give distinct keys.
inline fn key_at(i: u64) i64 {
    return asI(mix64(i));
}

// The value first stored for a key. Always odd, so never INT64_MIN.
inline fn val_of(k: i64) i64 {
    return asI(mix64(asU(k) ^ 0xA5A5A5A5A5A5A5A5) | 1);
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

inline fn sat_add(a: i64, span: i64) i64 {
    return if (a > I64_MAX - span) I64_MAX else a + span;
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

// `insert` returns an error union; the C++ driver would throw std::bad_alloc.
fn oom() noreturn {
    @branchHint(.cold);
    @panic("out of memory");
}

// Driver-side array allocation (untimed).
fn newSlice(comptime T: type, n: usize) []T {
    return alloc.alloc(T, n) catch oom();
}

// A B-tree with minimum degree t holding `len` keys has a bounded number of
// levels. Anything outside the bounds is not a valid B-tree of that degree.
fn check_height(case_name: []const u8, n: u64, len: u64, height: u64) void {
    var lo: u64 = 0;
    var hi: u64 = 0;
    if (len > 0) {
        lo = 1;
        var cap: u64 = 2 * MIN_DEGREE - 1; // max keys in a tree of `lo` levels
        while (cap < len) {
            lo += 1;
            cap = cap * (2 * MIN_DEGREE) + (2 * MIN_DEGREE - 1);
        }
        hi = 1;
        var need: u64 = 2 * MIN_DEGREE - 1; // min keys in a tree of `hi + 1` levels
        while (need <= len) {
            hi += 1;
            need = (need + 1) * MIN_DEGREE - 1;
        }
    }
    if (height < lo or height > hi) {
        fail(case_name, n, "height() = {d} but a B-tree with t=16 and {d} keys must have between {d} and {d} levels", .{ height, len, lo, hi });
    }
}

// Hash the observable state of the tree: its length, a full in-order scan,
// some point lookups, and some range queries with arbitrary bounds.
fn verify_full(case_name: []const u8, n: u64, t: *const BTree) u64 {
    var h: u64 = FOLD_INIT;
    const len: u64 = t.len();
    fold(&h, len);
    check_height(case_name, n, len, t.height());

    const bk = newSlice(i64, len + 1);
    defer alloc.free(bk);
    const bv = newSlice(i64, len + 1);
    defer alloc.free(bv);
    var c: u64 = t.range(I64_MIN, I64_MAX, bk, bv);
    fold(&h, c);
    for (0..c) |i| {
        fold(&h, asU(bk[i]));
        fold(&h, asU(bv[i]));
    }

    for (0..64) |j| {
        const k = key_at(rnd(101, j) % (2 * n));
        const v = t.get(k);
        fold(&h, if (v != null) 1 else 0);
        fold(&h, if (v) |x| asU(x) else 0);
    }

    var pk: [8]i64 = undefined;
    var pv: [8]i64 = undefined;
    const span: i64 = @divTrunc(I64_MAX, asI(len + 64)) * 16;
    for (0..32) |j| {
        const lo = asI(rnd(102, j));
        const hi = sat_add(lo, span);
        c = t.range(lo, hi, pk[0..8], pv[0..8]);
        fold(&h, c);
        for (0..c) |i| {
            fold(&h, asU(pk[i]));
            fold(&h, asU(pv[i]));
        }
    }

    c = t.range(-5, 5, pk[0..8], pv[0..8]);
    fold(&h, c);
    for (0..c) |i| {
        fold(&h, asU(pk[i]));
        fold(&h, asU(pv[i]));
    }
    fold(&h, t.range(5, 4, pk[0..8], pv[0..8])); // lo > hi
    fold(&h, t.range(I64_MIN, I64_MAX, pk[0..0], pv[0..0])); // limit 0
    return h;
}

// Insert key_at(0..n) with their initial values (untimed setup).
fn fill(t: *BTree, n: u64) void {
    for (0..n) |i| {
        const k = key_at(i);
        _ = t.insert(k, val_of(k)) catch oom();
    }
}

const Result = struct {
    ops: u64,
    ns: u64,
    checksum: u64,
    verify: u64,
};

// ------------------------------------------------------------------ cases

// insert_sequential: n inserts of ascending keys into an empty tree.
// insert_random:     n inserts of random keys into an empty tree.
fn case_insert(name: []const u8, n: u64, sequential: bool) Result {
    const ks = newSlice(i64, n);
    defer alloc.free(ks);
    const vs = newSlice(i64, n);
    defer alloc.free(vs);
    for (0..n) |i| {
        ks[i] = if (sequential) asI(i) -% asI(n / 2) else key_at(i);
        vs[i] = val_of(ks[i]);
    }
    var t = BTree.init(alloc);
    defer t.deinit();
    var acc: u64 = 0;
    const t0 = now_ns();
    for (0..n) |i| {
        acc +%= if (t.insert(ks[i], vs[i]) catch oom()) 1 else 0;
    }
    const ns = now_ns() - t0;
    return .{ .ops = n, .ns = ns, .checksum = acc, .verify = verify_full(name, n, &t) };
}

// get_hit:  n lookups of keys that are present, in random order.
// get_miss: n lookups of keys that are absent.
fn case_get(name: []const u8, n: u64, hit: bool) Result {
    var t = BTree.init(alloc);
    defer t.deinit();
    fill(&t, n);
    const q = newSlice(i64, n);
    defer alloc.free(q);
    for (0..n) |j| {
        q[j] = if (hit) key_at(rnd(3, j) % n) else key_at(n + j);
    }
    var acc: u64 = 0;
    const t0 = now_ns();
    for (0..n) |j| {
        if (t.get(q[j])) |v| {
            acc +%= asU(v) +% 1;
        }
    }
    const ns = now_ns() - t0;
    return .{ .ops = n, .ns = ns, .checksum = acc, .verify = verify_full(name, n, &t) };
}

// range_short: n/10 range queries that each return 100 entries.
// range_long:  200 range queries that each return n/10 entries.
fn case_range(name: []const u8, n: u64, is_short: bool) Result {
    var t = BTree.init(alloc);
    defer t.deinit();
    fill(&t, n);
    const sorted = newSlice(i64, n);
    defer alloc.free(sorted);
    for (0..n) |i| sorted[i] = key_at(i);
    std.mem.sortUnstable(i64, sorted, {}, std.sort.asc(i64));

    const span: u64 = if (is_short) @min(100, n) else @max(1, n / 10);
    const q: u64 = if (is_short) @max(1, n / 10) else 200;
    const limit: u64 = if (is_short) 128 else span;
    const lo = newSlice(i64, q);
    defer alloc.free(lo);
    const hi = newSlice(i64, q);
    defer alloc.free(hi);
    for (0..q) |j| {
        const start = rnd(if (is_short) 5 else 6, j) % (n - span + 1);
        lo[j] = sorted[start];
        hi[j] = sorted[start + span - 1];
    }
    const bk = newSlice(i64, limit);
    defer alloc.free(bk);
    const bv = newSlice(i64, limit);
    defer alloc.free(bv);
    var acc: u64 = 0;
    const t0 = now_ns();
    for (0..q) |j| {
        const c: u64 = t.range(lo[j], hi[j], bk, bv);
        acc +%= c;
        for (0..c) |x| {
            acc +%= asU(bk[x]) +% asU(bv[x]);
        }
    }
    const ns = now_ns() - t0;
    return .{ .ops = q, .ns = ns, .checksum = acc, .verify = verify_full(name, n, &t) };
}

// delete_random: remove half of the keys, in random order.
fn case_delete_random(name: []const u8, n: u64) Result {
    var t = BTree.init(alloc);
    defer t.deinit();
    fill(&t, n);
    const m = n / 2;
    const d = newSlice(i64, m);
    defer alloc.free(d);
    for (0..m) |j| d[j] = key_at(2 * j + 1);
    var acc: u64 = 0;
    const t0 = now_ns();
    for (0..m) |j| {
        acc +%= if (t.remove(d[j])) 1 else 0;
    }
    const ns = now_ns() - t0;

    var h = verify_full(name, n, &t);
    for (0..n) |i| { // removed keys are gone, the rest remain
        const v = t.get(key_at(i));
        fold(&h, if (v != null) 1 else 0);
        fold(&h, if (v) |x| asU(x) else 0);
    }
    for (0..16) |j| { // removing keys that were never present
        fold(&h, if (t.remove(key_at(n + j))) 1 else 0);
    }
    if (n >= 2) fold(&h, if (t.remove(key_at(1))) 1 else 0); // already removed
    fold(&h, t.len());
    return .{ .ops = m, .ns = ns, .checksum = acc, .verify = h };
}

// delete_sequential: remove every key in ascending order, leaving an empty tree.
fn case_delete_sequential(name: []const u8, n: u64) Result {
    var t = BTree.init(alloc);
    defer t.deinit();
    fill(&t, n);
    const sorted = newSlice(i64, n);
    defer alloc.free(sorted);
    for (0..n) |i| sorted[i] = key_at(i);
    std.mem.sortUnstable(i64, sorted, {}, std.sort.asc(i64));
    var acc: u64 = 0;
    const t0 = now_ns();
    for (0..n) |i| {
        acc +%= if (t.remove(sorted[i])) 1 else 0;
    }
    const ns = now_ns() - t0;

    var h = verify_full(name, n, &t);
    const m = @min(n, 100); // an emptied tree must be usable again
    for (0..m) |i| {
        const k = key_at(i);
        fold(&h, if (t.insert(k, val_of(k)) catch oom()) 1 else 0);
    }
    fold(&h, verify_full(name, n, &t));
    return .{ .ops = n, .ns = ns, .checksum = acc, .verify = h };
}

const OP_GET: u8 = 0;
const OP_INSERT: u8 = 1;
const OP_REMOVE: u8 = 2;
const OP_RANGE: u8 = 3;

// Run a precomputed operation stream; shared by `mixed` and `churn`.
inline fn run_ops(t: *BTree, op: []const u8, a: []const i64, b: []const i64, bk: []i64, bv: []i64) u64 {
    var acc: u64 = 0;
    const n = op.len;
    for (0..n) |j| {
        switch (op[j]) {
            OP_GET => {
                if (t.get(a[j])) |v| acc +%= asU(v) +% 1;
            },
            OP_INSERT => {
                acc +%= if (t.insert(a[j], b[j]) catch oom()) 1 else 0;
            },
            OP_REMOVE => {
                acc +%= if (t.remove(a[j])) 1 else 0;
            },
            else => {
                const c: u64 = t.range(a[j], b[j], bk, bv);
                acc +%= c;
                for (0..c) |x| acc +%= asU(bk[x]) +% asU(bv[x]);
            },
        }
    }
    return acc;
}

// mixed: n operations on a tree of n keys: 70% get, 12% insert, 12% remove,
// 6% range (about 32 entries each). Keys are drawn from a domain of 2n keys,
// half of which start out present.
fn case_mixed(name: []const u8, n: u64) Result {
    var t = BTree.init(alloc);
    defer t.deinit();
    fill(&t, n);
    const op = newSlice(u8, n);
    defer alloc.free(op);
    const a = newSlice(i64, n);
    defer alloc.free(a);
    const b = newSlice(i64, n);
    defer alloc.free(b);
    const span: i64 = @divTrunc(I64_MAX, asI(n + 64)) * 64;
    for (0..n) |j| {
        const r = rnd(9, j);
        const p = r % 100;
        const k = key_at((r >> 8) % (2 * n));
        a[j] = k;
        if (p < 70) {
            op[j] = OP_GET;
            b[j] = 0;
        } else if (p < 82) {
            op[j] = OP_INSERT;
            b[j] = asI(mix64(r) | 1);
        } else if (p < 94) {
            op[j] = OP_REMOVE;
            b[j] = 0;
        } else {
            op[j] = OP_RANGE;
            b[j] = sat_add(k, span);
        }
    }
    var bk: [64]i64 = undefined;
    var bv: [64]i64 = undefined;
    const t0 = now_ns();
    const acc = run_ops(&t, op, a, b, bk[0..64], bv[0..64]);
    const ns = now_ns() - t0;
    return .{ .ops = n, .ns = ns, .checksum = acc, .verify = verify_full(name, n, &t) };
}

// churn: n write-heavy operations on an initially empty tree, over a domain
// of n/16 keys. The stream alternates between growing phases (75% insert,
// 5% remove) and shrinking phases (5% insert, 75% remove); the rest is 15%
// get and 5% range.
fn case_churn(name: []const u8, n: u64) Result {
    var t = BTree.init(alloc);
    defer t.deinit();
    const domain: u64 = @max(1, n / 16);
    const op = newSlice(u8, n);
    defer alloc.free(op);
    const a = newSlice(i64, n);
    defer alloc.free(a);
    const b = newSlice(i64, n);
    defer alloc.free(b);
    const span: i64 = @divTrunc(I64_MAX, asI(domain + 64)) * 16;
    for (0..n) |j| {
        const r = rnd(10, j);
        const p = r % 100;
        const k = key_at((r >> 8) % domain);
        const grow = ((j * 8 / n) % 2) == 0;
        const insert_below: u64 = if (grow) 75 else 5;
        a[j] = k;
        if (p < insert_below) {
            op[j] = OP_INSERT;
            b[j] = asI(mix64(r) | 1);
        } else if (p < 80) {
            op[j] = OP_REMOVE;
            b[j] = 0;
        } else if (p < 95) {
            op[j] = OP_GET;
            b[j] = 0;
        } else {
            op[j] = OP_RANGE;
            b[j] = sat_add(k, span);
        }
    }
    var bk: [64]i64 = undefined;
    var bv: [64]i64 = undefined;
    const t0 = now_ns();
    const acc = run_ops(&t, op, a, b, bk[0..64], bv[0..64]);
    const ns = now_ns() - t0;
    return .{ .ops = n, .ns = ns, .checksum = acc, .verify = verify_full(name, n, &t) };
}

// ------------------------------------------------------------------- main

const CASES = [_][]const u8{
    "insert_sequential", "insert_random", "get_hit",           "get_miss", "range_short",
    "range_long",        "delete_random", "delete_sequential", "mixed",    "churn",
};

fn run_case(name: []const u8, n: u64) Result {
    const eq = std.mem.eql;
    if (eq(u8, name, "insert_sequential")) return case_insert(name, n, true);
    if (eq(u8, name, "insert_random")) return case_insert(name, n, false);
    if (eq(u8, name, "get_hit")) return case_get(name, n, true);
    if (eq(u8, name, "get_miss")) return case_get(name, n, false);
    if (eq(u8, name, "range_short")) return case_range(name, n, true);
    if (eq(u8, name, "range_long")) return case_range(name, n, false);
    if (eq(u8, name, "delete_random")) return case_delete_random(name, n);
    if (eq(u8, name, "delete_sequential")) return case_delete_sequential(name, n);
    if (eq(u8, name, "mixed")) return case_mixed(name, n);
    if (eq(u8, name, "churn")) return case_churn(name, n);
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
