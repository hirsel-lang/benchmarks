// R-tree benchmark driver (Zig). This is a line-for-line port of the
// canonical driver, lang/cpp/driver.cpp, and must produce identical
// "checksum" and "verify" values for a correct R-tree. Targets Zig 0.17.0
// (uses the `std.process.Init` main signature and the `std.Io` interface for
// the clock and stdout/stderr).
//
// usage: driver <case|all> <n> <reps> <warmup>
//
// For each repetition of each case, prints one JSON line:
//   {"case":"search_small","n":1000,"rep":0,"warmup":true,"ops":1000,
//    "ns":12345,"checksum":"...","verify":"..."}
//
// Each repetition has three parts:
//   setup   (untimed)  build the workload arrays and, if needed, the tree
//   timed   (timed)    a tight loop of tree operations; results are combined
//                      into "checksum" (wrapping arithmetic). The insert
//                      cases run it in several rounds and add the times up;
//                      the work between rounds is untimed
//   verify  (untimed)  query the tree; results are hashed into "verify"
//
// Two correct R-trees may have different shapes (tie-breaking is left to the
// implementation), so nothing that is hashed depends on the shape: search
// results are sets and are hashed independently of their order, nearest()
// results are fully determined, and height() and nodeCount() are only
// checked against bounds that every legal tree meets.
//
// The timed loops only read precomputed arrays and combine what the tree
// returns; they never compute a workload value from a returned id. Their
// accumulators are 32-bit (lo and hi halves of the checksum), so that every
// value in a hot loop is a small integer in every language.

const std = @import("std");
const RTree = @import("rtree.zig").RTree;

const Io = std.Io;

// All driver-side allocations, and the tree's, use the C allocator (libc is
// linked), matching malloc/new in the C++ driver.
const alloc = std.heap.c_allocator;

// The process Io instance (set once in main); used for the clock and output.
var g_io: Io = undefined;

// ---------------------------------------------------------------- helpers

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

inline fn b2u(b: bool) u64 {
    return if (b) 1 else 0;
}

// Monotonic clock. On macOS `.awake` is CLOCK_UPTIME_RAW, the same clock
// libc++'s std::chrono::steady_clock uses; on Linux it is CLOCK_MONOTONIC.
inline fn now_ns() u64 {
    const ts = Io.Clock.awake.now(g_io);
    return @intCast(ts.nanoseconds);
}

fn fail(case_name: []const u8, n: u64, comptime fmt: []const u8, args: anytype) noreturn {
    var buf: [1024]u8 = undefined;
    var w = Io.File.stderr().writerStreaming(g_io, &buf);
    w.interface.print("FAIL {s} n={d}: " ++ fmt ++ "\n", .{ case_name, n } ++ args) catch {};
    w.interface.flush() catch {};
    std.process.exit(1);
}

// Operations that may allocate return an error union; the C++ driver would
// throw std::bad_alloc.
fn oom() noreturn {
    @branchHint(.cold);
    @panic("out of memory");
}

// Driver-side array allocation (untimed).
fn newSlice(comptime T: type, n: usize) []T {
    return alloc.alloc(T, n) catch oom();
}

// Coordinates are integers in [0, W).
const W: i64 = 1 << 20;
const WU: u64 = 1 << 20;
const MAX_ID: i32 = 2147483647;

// The id of the i-th workload entry: a bijection from i < 2^30 onto the even
// numbers in [0, 2^31). Odd ids are left for the edge cases of verify_full.
inline fn id_of(i: u64) i32 {
    return @intCast(((i *% 0x9E3779B1) & 0x3FFFFFFF) << 1);
}

inline fn asU32(x: i32) u32 {
    return @bitCast(x);
}

// 32-bit mix of an id, for the checksums of the timed loops (wrapping u32
// multiplication).
inline fn idmix(a: u32) u32 {
    return a *% 0x9E3779B1;
}

// Fold the ids a search returned (the j-th search of a timed loop) into the
// two halves of a checksum, independently of their order.
inline fn take_set(lo: *u32, hi: *u32, j: u64, ids: []const i32, t: u64) void {
    var s: u32 = 0;
    var x: u32 = 0;
    for (0..t) |i| {
        s +%= idmix(asU32(ids[i]));
        x ^= asU32(ids[i]);
    }
    lo.* +%= s ^ @as(u32, @truncate(j));
    hi.* +%= x +% @as(u32, @truncate(t));
}

// Fold the ids nearest() returned (in order) into the two halves of a
// checksum.
inline fn take_list(lo: *u32, hi: *u32, j: u64, ids: []const i32, c: u64) void {
    for (0..c) |i| {
        lo.* +%= idmix(asU32(ids[i]) ^ @as(u32, @truncate(i)));
        hi.* +%= asU32(ids[i]) ^ @as(u32, @truncate(j));
    }
    hi.* +%= @as(u32, @truncate(c));
}

inline fn halves(lo: u32, hi: u32) u64 {
    return (@as(u64, hi) << 32) | @as(u64, lo);
}

inline fn clamp(v: i64, lo: i64, hi: i64) i64 {
    return if (v < lo) lo else (if (v > hi) hi else v);
}

// floor(sqrt(v)) for v < 2^62, by bisection (exact in every language).
fn isqrt(v: u64) u64 {
    var lo: u64 = 0;
    var hi: u64 = 1 << 31;
    while (lo < hi) {
        const mid = (lo + hi + 1) / 2;
        if (mid * mid <= v) lo = mid else hi = mid - 1;
    }
    return lo;
}

// The side of a square window that holds about `per` entries' worth of area
// when n entries are spread over the whole domain (clamped to [1, W]).
fn side_for(per: u64, n: u64) i64 {
    return clamp(@intCast(isqrt(per * (@as(u64, 1) << 40) / n)), 1, W);
}

// --------------------------------------------------------- workload data
//
// Data: rectangles of mixed sizes (20% points, 70% small with sides below
// 128, 9.8% medium with sides below 1024, 0.2% large with sides below 2^14),
// 70% of them around 4096 cluster centres (each with a spread between 2^11
// and 2^15) and 30% spread uniformly, and 1% exact copies of an earlier
// rectangle (under a different id). 64 square holes of side 2^14, on a
// grid of pitch 2^17, are kept empty: a rectangle that would overlap a hole
// is moved to the right of it. The search_miss queries lie inside the holes.

const CLUSTERS: u64 = 4096;
const HOLE_PITCH: i64 = 1 << 17;
const HOLE_SIDE: i64 = 1 << 14;
const HOLE_OFF: i64 = (HOLE_PITCH - HOLE_SIDE) / 2; // start of a hole in its cell

const Rects = struct {
    x0: []i32,
    y0: []i32,
    x1: []i32,
    y1: []i32,
    id: []i32,

    fn init(count: u64) Rects {
        return .{
            .x0 = newSlice(i32, count),
            .y0 = newSlice(i32, count),
            .x1 = newSlice(i32, count),
            .y1 = newSlice(i32, count),
            .id = newSlice(i32, count),
        };
    }

    fn clone(self: *const Rects) Rects {
        const r = Rects.init(self.x0.len);
        @memcpy(r.x0, self.x0);
        @memcpy(r.y0, self.y0);
        @memcpy(r.x1, self.x1);
        @memcpy(r.y1, self.y1);
        @memcpy(r.id, self.id);
        return r;
    }

    fn deinit(self: *Rects) void {
        alloc.free(self.x0);
        alloc.free(self.y0);
        alloc.free(self.x1);
        alloc.free(self.y1);
        alloc.free(self.id);
    }
};

// Does [lo, hi] (at most 2^15 long) overlap a hole on one axis? Only the
// last hole starting at or before hi can overlap it.
fn hole_axis(lo: i64, hi: i64) bool {
    if (hi < HOLE_OFF) return false;
    const start = @divTrunc(hi - HOLE_OFF, HOLE_PITCH) * HOLE_PITCH + HOLE_OFF;
    return lo <= start + HOLE_SIDE - 1;
}

// The rectangle of width w and height h (both below 2^15) centred on
// (cx, cy), clipped to the domain and moved out of the holes.
fn make_rect(cx: i64, cy: i64, w: i64, h: i64, out: []i32) void {
    var x0 = clamp(cx - @divTrunc(w, 2), 0, W - 1);
    var x1 = @min(x0 + w, W - 1);
    const y0 = clamp(cy - @divTrunc(h, 2), 0, W - 1);
    const y1 = @min(y0 + h, W - 1);
    if (hole_axis(x0, x1) and hole_axis(y0, y1)) {
        x0 += HOLE_SIDE + w; // just right of the hole, before the next one
        x1 = @min(x0 + w, W - 1);
    }
    out[0] = @intCast(x0);
    out[1] = @intCast(y0);
    out[2] = @intCast(x1);
    out[3] = @intCast(y1);
}

inline fn asI(x: u64) i64 {
    return @intCast(x);
}

// A point from the data's spatial distribution: 70% near a cluster centre,
// 30% uniform. r is a random number.
fn sample_point(r: u64, px: *i64, py: *i64) void {
    const b = mix64(r);
    if (r % 10 < 7) {
        const c = rnd(1, (r >> 8) % CLUSTERS); // the cluster's centre and spread
        const spread: u64 = @as(u64, 2048) << @intCast((c >> 40) % 5);
        const d = mix64(b);
        px.* = clamp(asI(c % WU) + asI(b % spread) - asI((b >> 32) % spread), 0, W - 1);
        py.* = clamp(asI((c >> 20) % WU) + asI(d % spread) - asI((d >> 32) % spread), 0, W - 1);
    } else {
        px.* = asI(b % WU);
        py.* = asI((b >> 32) % WU);
    }
}

// Entries first .. first + count - 1 of the workload (entry i gets id_of(i)).
// Copies refer to earlier entries of the same call.
fn gen_entries(d: *Rects, first: u64, count: u64) void {
    for (0..count) |k| {
        const i = first + k;
        const r = rnd(2, i);
        const a = mix64(r);
        d.id[k] = id_of(i);
        if (k > 0 and (r >> 40) % 100 == 0) { // an exact copy of an earlier rectangle
            const src = (r >> 48) % k;
            d.x0[k] = d.x0[src];
            d.y0[k] = d.y0[src];
            d.x1[k] = d.x1[src];
            d.y1[k] = d.y1[src];
            continue;
        }
        const kind = r % 1000;
        var w: i64 = 0;
        var h: i64 = 0;
        if (kind < 200) { // a point
        } else if (kind < 900) {
            w = asI(a % 128);
            h = asI((a >> 16) % 128);
        } else if (kind < 998) {
            w = asI(a % 1024);
            h = asI((a >> 16) % 1024);
        } else {
            w = asI(a % 16384);
            h = asI((a >> 16) % 16384);
        }
        var cx: i64 = 0;
        var cy: i64 = 0;
        sample_point(mix64(a), &cx, &cy);
        var out: [4]i32 = undefined;
        make_rect(cx, cy, w, h, &out);
        d.x0[k] = out[0];
        d.y0[k] = out[1];
        d.x1[k] = out[2];
        d.y1[k] = out[3];
    }
}

fn insert_all(t: *RTree, d: *const Rects, count: u64) void {
    for (0..count) |i| t.insert(d.x0[i], d.y0[i], d.x1[i], d.y1[i], d.id[i]) catch oom();
}

// A query window of about side s (each side between s/2 and 3s/2) around a
// point of the data distribution.
fn make_window(r: u64, s: i64, out: []i32) void {
    var px: i64 = 0;
    var py: i64 = 0;
    sample_point(r, &px, &py);
    const a = mix64(r ^ 0x5555555555555555);
    const su: u64 = @intCast(s + 1);
    const w = @divTrunc(s, 2) + asI(a % su);
    const h = @divTrunc(s, 2) + asI((a >> 32) % su);
    const x0 = clamp(px - @divTrunc(w, 2), 0, W - 1);
    const y0 = clamp(py - @divTrunc(h, 2), 0, W - 1);
    out[0] = @intCast(x0);
    out[1] = @intCast(y0);
    out[2] = @intCast(@min(x0 + w, W - 1));
    out[3] = @intCast(@min(y0 + h, W - 1));
}

// A query window inside one of the 64 holes (so it matches nothing), with
// sides between 1 and 2^13.
fn make_miss(r: u64, out: []i32) void {
    const a = mix64(r);
    const hx = asI(r % 8) * HOLE_PITCH + HOLE_OFF;
    const hy = asI((r >> 3) % 8) * HOLE_PITCH + HOLE_OFF;
    const w = 1 + asI(a % @as(u64, @intCast(@divTrunc(HOLE_SIDE, 2))));
    const h = 1 + asI((a >> 16) % @as(u64, @intCast(@divTrunc(HOLE_SIDE, 2))));
    const x0 = hx + asI((a >> 32) % @as(u64, @intCast(HOLE_SIDE - w)));
    const y0 = hy + asI((a >> 48) % @as(u64, @intCast(HOLE_SIDE - h)));
    out[0] = @intCast(x0);
    out[1] = @intCast(y0);
    out[2] = @intCast(x0 + w - 1);
    out[3] = @intCast(y0 + h - 1);
}

// A point query (as a degenerate window) at a random point inside a random
// one of the first n entries of d, so that it matches at least that entry
// while it is in the tree.
fn stab_point(r: u64, d: *const Rects, n: u64, out: []i32) void {
    const e = r % n;
    const a = mix64(r);
    const px: i32 = d.x0[e] + @as(i32, @intCast(a % @as(u64, @intCast(d.x1[e] - d.x0[e] + 1))));
    const py: i32 = d.y0[e] + @as(i32, @intCast((a >> 32) % @as(u64, @intCast(d.y1[e] - d.y0[e] + 1))));
    out[0] = px;
    out[2] = px;
    out[1] = py;
    out[3] = py;
}

// Z-order (Morton) code of a point: the bits of x and y interleaved.
fn morton(x: u64, y: u64) u64 {
    var z: u64 = 0;
    for (0..20) |b| {
        const s: u6 = @intCast(b);
        z |= ((x >> s) & 1) << (2 * s);
        z |= ((y >> s) & 1) << (2 * s + 1);
    }
    return z;
}

// ------------------------------------------------------------ verification

// The legal range of height() and nodeCount() for a tree of `len` entries
// with at most 16 and (except the root) at least 6 entries per node, and an
// internal root with at least 2 children.
fn check_shape(case_name: []const u8, n: u64, t: *RTree) void {
    const len: u64 = t.len();
    const ht: u64 = t.height();
    const nc: u64 = t.nodeCount();
    if (len == 0) {
        if (ht != 0) fail(case_name, n, "height() of an empty tree is {d}, not 0", .{ht});
        if (nc != 0) fail(case_name, n, "node_count() of an empty tree is {d}, not 0", .{nc});
        return;
    }
    // Fewest levels: a node holds at most 16 entries, so h levels hold at
    // most 16^h. Most levels: 2 * 6^(h-1) entries are needed for h >= 2.
    var hmin: u64 = 1;
    var cap: u64 = 16;
    while (cap < len) {
        cap *= 16;
        hmin += 1;
    }
    var hmax: u64 = 1;
    var need: u64 = 12;
    while (need <= len) {
        need *= 6;
        hmax += 1;
    }
    if (ht < hmin or ht > hmax) {
        fail(case_name, n, "height() = {d} is impossible for {d} entries (it must be between {d} and {d})", .{ ht, len, hmin, hmax });
    }
    // Fewest nodes: every level has at least ceil(below / 16) nodes. Most
    // nodes: every level below the root has at most floor(below / 6), plus
    // the root.
    var nlo: u64 = 0;
    var c: u64 = len;
    while (true) {
        c = (c + 15) / 16;
        nlo += c;
        if (!(c > 1)) break;
    }
    var nhi: u64 = 1;
    c = len / 6;
    while (c > 0) {
        nhi += c;
        c /= 6;
    }
    if (nc < nlo or nc > nhi) {
        fail(case_name, n, "node_count() = {d} is impossible for {d} entries (it must be between {d} and {d})", .{ nc, len, nlo, nhi });
    }
}

// Hash a set of ids independently of their order.
fn fold_set(h: *u64, ids: []const i32, t: u64) void {
    var s: u64 = 0;
    var x: u64 = 0;
    for (0..t) |i| {
        const e = mix64(@as(u64, asU32(ids[i])));
        s +%= e;
        x ^= e;
    }
    fold(h, t);
    fold(h, s);
    fold(h, x);
}

// Run one search through a buffer large enough for any answer, check that
// the answer fits, and hash it.
fn search_fold(case_name: []const u8, n: u64, t: *RTree, h: *u64, buf: []i32, x0: i64, y0: i64, x1: i64, y1: i64) u64 {
    const got: u64 = t.search(@intCast(x0), @intCast(y0), @intCast(x1), @intCast(y1), buf);
    if (got > t.len()) fail(case_name, n, "search() reports more matches than len()", .{});
    fold_set(h, buf, got);
    return got;
}

// Is v in the ascending slice a?
fn sorted_contains(a: []const i32, v: i32) bool {
    var lo: usize = 0;
    var hi: usize = a.len;
    while (lo < hi) {
        const mid = lo + (hi - lo) / 2;
        if (a[mid] < v) lo = mid + 1 else hi = mid;
    }
    return lo < a.len and a[lo] == v;
}

// Rectangles inserted (and removed again) by verify_full, with odd ids.
const EDGE = [6][5]i32{
    .{ 0, 0, 0, 0, 1 }, // the smallest point
    .{ 1048575, 1048575, 1048575, 1048575, MAX_ID }, // the largest point, the largest id
    .{ 0, 0, 1048575, 1048575, 3 }, // the whole domain
    .{ 5, 100, 5, 900000, 5 }, // a vertical line
    .{ 777777, 333333, 777800, 333400, 7 }, // the same rectangle ...
    .{ 777777, 333333, 777800, 333400, 9 }, // ... twice
};

// Hash the observable state of the tree: its length, the set of all ids, the
// answers to window, point and nearest queries, then the effect of inserting
// and removing some special entries. Checks height() and nodeCount()
// against the bounds every legal tree meets, and that search() respects its
// cap. The tree is left with the entries it had.
fn verify_full(case_name: []const u8, n: u64, t: *RTree) u64 {
    var h: u64 = FOLD_INIT;
    const len: u64 = t.len();
    fold(&h, len);
    check_shape(case_name, n, t);
    const buf = newSlice(i32, len + 16);
    defer alloc.free(buf);

    // Every entry, through a search of the whole domain.
    var got = search_fold(case_name, n, t, &h, buf, 0, 0, W - 1, W - 1);
    if (got != len) {
        fail(case_name, n, "a search of the whole domain finds {d} entries, but len() = {d}", .{ got, len });
    }
    const all = newSlice(i32, len);
    defer alloc.free(all);
    @memcpy(all, buf[0..len]);
    std.mem.sort(i32, all, {}, std.sort.asc(i32));
    for (1..@max(len, 1)) |i| {
        if (all[i] == all[i - 1]) fail(case_name, n, "a search reports the same id twice", .{});
    }

    // The cap: nothing is written with cap 0, and with cap 3 three distinct
    // ids of the answer are written. Either way the total is returned.
    buf[0] = -1;
    got = t.search(0, 0, @intCast(W - 1), @intCast(W - 1), buf[0..0]);
    if (got != len or buf[0] != -1) fail(case_name, n, "search() with cap 0 must write nothing and return the total", .{});
    if (len >= 3) {
        got = t.search(0, 0, @intCast(W - 1), @intCast(W - 1), buf[0..3]);
        if (got != len) fail(case_name, n, "search() with a small cap must still return the total", .{});
        for (0..3) |i| {
            if (!sorted_contains(all, buf[i]) or (i > 0 and buf[i] == buf[0]) or
                (i > 1 and buf[i] == buf[1]))
            {
                fail(case_name, n, "search() with a small cap must write distinct ids of the answer", .{});
            }
        }
    }

    // A grid of 8 x 8 tiles.
    var ty: i64 = 0;
    while (ty < 8) : (ty += 1) {
        var tx: i64 = 0;
        while (tx < 8) : (tx += 1) {
            const s: i64 = @divTrunc(W, 8);
            _ = search_fold(case_name, n, t, &h, buf, tx * s, ty * s, tx * s + s - 1, ty * s + s - 1);
        }
    }
    // Windows of three sizes, points, and windows in the holes.
    const sides = [3]i64{ side_for(2, n), side_for(100, n), side_for(1000, n) };
    for (0..48) |j| {
        var q: [4]i32 = undefined;
        make_window(rnd(20, j), sides[j % 3], &q);
        _ = search_fold(case_name, n, t, &h, buf, q[0], q[1], q[2], q[3]);
    }
    for (0..32) |j| {
        var px: i64 = 0;
        var py: i64 = 0;
        sample_point(rnd(21, j), &px, &py);
        _ = search_fold(case_name, n, t, &h, buf, px, py, px, py);
    }
    for (0..8) |j| {
        var q: [4]i32 = undefined;
        make_miss(rnd(22, j), &q);
        _ = search_fold(case_name, n, t, &h, buf, q[0], q[1], q[2], q[3]);
    }

    // Nearest neighbours: k = 1, 8 and more than len, and k = 0.
    var near: [32]i32 = undefined;
    for (0..24) |j| {
        var px: i64 = 0;
        var py: i64 = 0;
        sample_point(rnd(23, j), &px, &py);
        const k: u64 = if (j % 3 == 0) 1 else (if (j % 3 == 1) 8 else 17);
        const c: u64 = t.nearest(@intCast(px), @intCast(py), k, &near) catch oom();
        if (c != @min(k, len)) fail(case_name, n, "nearest() must return min(k, len()) ids", .{});
        fold(&h, c);
        for (0..c) |i| fold(&h, @as(u64, asU32(near[i])));
    }
    if ((t.nearest(0, 0, 0, &near) catch oom()) != 0) fail(case_name, n, "nearest() with k = 0 must return 0", .{});

    // Special entries: extreme coordinates and ids, the whole domain, a
    // line, and one rectangle twice.
    for (0..6) |e| t.insert(EDGE[e][0], EDGE[e][1], EDGE[e][2], EDGE[e][3], EDGE[e][4]) catch oom();
    fold(&h, t.len());
    check_shape(case_name, n, t);
    const big = newSlice(i32, len + 32);
    defer alloc.free(big);
    _ = search_fold(case_name, n, t, &h, big, 0, 0, 0, 0);
    _ = search_fold(case_name, n, t, &h, big, W - 1, W - 1, W - 1, W - 1);
    _ = search_fold(case_name, n, t, &h, big, 777777, 333333, 777800, 333400);
    _ = search_fold(case_name, n, t, &h, big, 5, 900000, 5, 900000);
    _ = search_fold(case_name, n, t, &h, big, 0, 950000, 4, 1000000); // just misses the line ...
    _ = search_fold(case_name, n, t, &h, big, 6, 0, 6, 99); // ... and so does this
    var c: u64 = t.nearest(@intCast(W - 1), @intCast(W - 1), 3, &near) catch oom();
    fold(&h, c);
    for (0..c) |i| fold(&h, @as(u64, asU32(near[i])));
    c = t.nearest(777790, 333350, 2, &near) catch oom();
    fold(&h, c);
    for (0..c) |i| fold(&h, @as(u64, asU32(near[i])));

    // Removal: only an entry with exactly that rectangle and id goes.
    fold(&h, b2u(t.remove(0, 0, 0, 0, 3) catch oom())); // wrong id
    fold(&h, b2u(t.remove(0, 0, 0, 1, 1) catch oom())); // wrong rectangle
    fold(&h, b2u(t.remove(0, 0, 0, 0, 1) catch oom()));
    fold(&h, b2u(t.remove(0, 0, 0, 0, 1) catch oom())); // already gone
    fold(&h, b2u(t.remove(777777, 333333, 777800, 333400, 7) catch oom()));
    _ = search_fold(case_name, n, t, &h, big, 777777, 333333, 777800, 333400);
    for (1..6) |e| {
        if (e == 4) continue;
        fold(&h, b2u(t.remove(EDGE[e][0], EDGE[e][1], EDGE[e][2], EDGE[e][3], EDGE[e][4]) catch oom()));
    }
    fold(&h, t.len());
    check_shape(case_name, n, t);
    if (t.len() != len) fail(case_name, n, "len() is wrong after inserting and removing entries", .{});
    got = search_fold(case_name, n, t, &h, buf, 0, 0, W - 1, W - 1);
    if (got != len) fail(case_name, n, "a search of the whole domain disagrees with len()", .{});
    if (len == 0) {
        fold(&h, b2u(t.remove(0, 0, 0, 0, 1) catch oom())); // remove from an empty tree
        fold(&h, t.nearest(5, 5, 4, &near) catch oom());
    }
    return h;
}

const Result = struct {
    ops: u64,
    ns: u64,
    checksum: u64,
    verify: u64,
};

// ------------------------------------------------------------------ cases

// insert_random: 3 rounds that each insert the n entries, in the order they
//                were generated (spatially random), into an empty tree.
// insert_sorted: 4 rounds of the same with the entries in Z-order of their
//                centres, as data from a spatially sorted source arrives.
// Each round builds a new tree; the previous one is destroyed untimed. Below
// 1,000,000 entries there are fewer rounds (at least 1), to keep the test
// suite fast.
fn case_insert(name: []const u8, n: u64, sorted: bool) Result {
    const rounds: u64 = if (sorted) std.math.clamp(n / 250000, 1, 4) else std.math.clamp(n / 330000, 1, 3);
    var d = Rects.init(n);
    defer d.deinit();
    gen_entries(&d, 0, n);
    if (sorted) {
        const key = newSlice(u64, n);
        defer alloc.free(key);
        for (0..n) |i| {
            const cx = (@as(u64, @intCast(d.x0[i])) + @as(u64, @intCast(d.x1[i]))) / 2;
            const cy = (@as(u64, @intCast(d.y0[i])) + @as(u64, @intCast(d.y1[i]))) / 2;
            key[i] = (morton(cx, cy) << 24) | i; // distinct keys: n < 2^24
        }
        std.mem.sort(u64, key, {}, std.sort.asc(u64));
        const s = Rects.init(n);
        for (0..n) |j| {
            const i = key[j] & 0xFFFFFF;
            s.x0[j] = d.x0[i];
            s.y0[j] = d.y0[i];
            s.x1[j] = d.x1[i];
            s.y1[j] = d.y1[i];
            s.id[j] = d.id[i];
        }
        d.deinit();
        d = s;
    }
    var acc: u64 = 0;
    var ns: u64 = 0;
    var h: u64 = FOLD_INIT;
    for (0..rounds) |round| {
        var t = RTree.init(alloc);
        defer t.deinit();
        const t0 = now_ns();
        for (0..n) |i| {
            t.insert(d.x0[i], d.y0[i], d.x1[i], d.y1[i], d.id[i]) catch oom();
        }
        ns += now_ns() - t0;
        acc +%= t.len();
        if (round + 1 == rounds) fold(&h, verify_full(name, n, &t));
    }
    return .{ .ops = rounds * n, .ns = ns, .checksum = acc, .verify = h };
}

// All on a tree of the n entries:
// search_small: n windows around points of the data distribution, sized to
//               match about 10 entries each.
// search_large: n / 16 windows sized to match about 1000 entries each.
// search_miss:  2n windows inside the empty holes, which match nothing but
//               overlap the bounding rectangles of nearby nodes.
// point:        n points, each inside a random entry (stabbing queries).
const Q_SMALL: u8 = 0;
const Q_LARGE: u8 = 1;
const Q_MISS: u8 = 2;
const Q_POINT: u8 = 3;

fn case_search(name: []const u8, n: u64, kind: u8) Result {
    const count: u64 = if (kind == Q_LARGE) @max(1, n / 16) else (if (kind == Q_MISS) 2 * n else n);
    var d = Rects.init(n);
    defer d.deinit();
    gen_entries(&d, 0, n);
    var t = RTree.init(alloc);
    defer t.deinit();
    insert_all(&t, &d, n);
    const q = newSlice(i32, 4 * count);
    defer alloc.free(q);
    const s: i64 = if (kind == Q_LARGE) side_for(1000, n) else side_for(2, n);
    for (0..count) |j| {
        const r = rnd(10 + @as(u64, kind), j);
        if (kind == Q_MISS) {
            make_miss(r, q[4 * j ..][0..4]);
        } else if (kind == Q_POINT) {
            stab_point(r, &d, n, q[4 * j ..][0..4]);
        } else {
            make_window(r, s, q[4 * j ..][0..4]);
        }
    }
    const cap: u64 = n + 16;
    const out = newSlice(i32, cap);
    defer alloc.free(out);
    var lo: u32 = 0;
    var hi: u32 = 0;
    const t0 = now_ns();
    for (0..count) |j| {
        const got: u64 = t.search(q[4 * j], q[4 * j + 1], q[4 * j + 2], q[4 * j + 3], out);
        if (got > cap) fail(name, n, "search() reports more matches than the tree holds", .{});
        take_set(&lo, &hi, j, out, got);
    }
    const ns = now_ns() - t0;
    return .{ .ops = count, .ns = ns, .checksum = halves(lo, hi), .verify = verify_full(name, n, &t) };
}

// nearest: n / 4 queries for the 8 entries nearest to a point of the data
// distribution, on a tree of the n entries.
fn case_nearest(name: []const u8, n: u64) Result {
    const k: u64 = 8;
    const count: u64 = @max(1, n / 4);
    var d = Rects.init(n);
    defer d.deinit();
    gen_entries(&d, 0, n);
    var t = RTree.init(alloc);
    defer t.deinit();
    insert_all(&t, &d, n);
    const px = newSlice(i32, count);
    defer alloc.free(px);
    const py = newSlice(i32, count);
    defer alloc.free(py);
    for (0..count) |j| {
        var x: i64 = 0;
        var y: i64 = 0;
        sample_point(rnd(14, j), &x, &y);
        px[j] = @intCast(x);
        py[j] = @intCast(y);
    }
    var out: [8]i32 = undefined;
    var lo: u32 = 0;
    var hi: u32 = 0;
    const t0 = now_ns();
    for (0..count) |j| {
        const c: u64 = t.nearest(px[j], py[j], k, &out) catch oom();
        take_list(&lo, &hi, j, &out, c);
    }
    const ns = now_ns() - t0;
    return .{ .ops = count, .ns = ns, .checksum = halves(lo, hi), .verify = verify_full(name, n, &t) };
}

// remove: remove all n entries of a tree in random order, which empties it.
// The emptied tree is verified, refilled with a few entries and verified
// again.
fn case_remove(name: []const u8, n: u64) Result {
    var d = Rects.init(n);
    defer d.deinit();
    gen_entries(&d, 0, n);
    const order = newSlice(u64, n);
    defer alloc.free(order);
    for (0..n) |j| order[j] = j;
    var j: u64 = n - 1;
    while (j > 0) : (j -= 1) { // a random permutation (Fisher-Yates)
        std.mem.swap(u64, &order[j], &order[rnd(15, j) % (j + 1)]);
    }
    var r = Rects.init(n);
    defer r.deinit();
    for (0..n) |jj| {
        const i = order[jj];
        r.x0[jj] = d.x0[i];
        r.y0[jj] = d.y0[i];
        r.x1[jj] = d.x1[i];
        r.y1[jj] = d.y1[i];
        r.id[jj] = d.id[i];
    }
    var t = RTree.init(alloc);
    defer t.deinit();
    insert_all(&t, &d, n);
    var lo: u32 = 0;
    var hi: u32 = 0;
    const t0 = now_ns();
    for (0..n) |jj| {
        const ok = t.remove(r.x0[jj], r.y0[jj], r.x1[jj], r.y1[jj], r.id[jj]) catch oom();
        lo +%= if (ok) @as(u32, @truncate(jj)) else 1;
        hi +%= if (ok) 1 else 0;
    }
    const ns = now_ns() - t0;
    var h: u64 = FOLD_INIT;
    fold(&h, verify_full(name, n, &t));
    const again: u64 = @min(n, 100); // an emptied tree must be usable again
    insert_all(&t, &d, again);
    fold(&h, verify_full(name, n, &t));
    return .{ .ops = n, .ns = ns, .checksum = halves(lo, hi), .verify = h };
}

// move: n steps of a moving-objects simulation on a tree of n entries: each
// step removes a random entry and inserts it again (same id and size) up to
// 1024 units away from where it was.
fn case_move(name: []const u8, n: u64) Result {
    const count: u64 = n;
    var d = Rects.init(n);
    defer d.deinit();
    gen_entries(&d, 0, n);
    var t = RTree.init(alloc);
    defer t.deinit();
    insert_all(&t, &d, n);
    var cur = d.clone();
    defer cur.deinit();
    var from = Rects.init(count);
    defer from.deinit();
    var to = Rects.init(count);
    defer to.deinit();
    for (0..count) |j| {
        const r = rnd(16, j);
        const e = r % n;
        const w: i64 = @as(i64, cur.x1[e]) - cur.x0[e];
        const h: i64 = @as(i64, cur.y1[e]) - cur.y0[e];
        const cx: i64 = @divTrunc(@as(i64, cur.x0[e]) + cur.x1[e], 2) + asI((r >> 32) % 2049) - 1024;
        const cy: i64 = @divTrunc(@as(i64, cur.y0[e]) + cur.y1[e], 2) + asI((r >> 44) % 2049) - 1024;
        from.x0[j] = cur.x0[e];
        from.y0[j] = cur.y0[e];
        from.x1[j] = cur.x1[e];
        from.y1[j] = cur.y1[e];
        from.id[j] = cur.id[e];
        var out: [4]i32 = undefined;
        make_rect(cx, cy, w, h, &out);
        cur.x0[e] = out[0];
        to.x0[j] = out[0];
        cur.y0[e] = out[1];
        to.y0[j] = out[1];
        cur.x1[e] = out[2];
        to.x1[j] = out[2];
        cur.y1[e] = out[3];
        to.y1[j] = out[3];
        to.id[j] = cur.id[e];
    }
    var lo: u32 = 0;
    var hi: u32 = 0;
    const t0 = now_ns();
    for (0..count) |j| {
        const ok = t.remove(from.x0[j], from.y0[j], from.x1[j], from.y1[j], from.id[j]) catch oom();
        t.insert(to.x0[j], to.y0[j], to.x1[j], to.y1[j], to.id[j]) catch oom();
        lo +%= if (ok) @as(u32, @truncate(j)) else 1;
        hi +%= if (ok) 1 else 0;
    }
    const ns = now_ns() - t0;
    return .{ .ops = 2 * count, .ns = ns, .checksum = halves(lo, hi), .verify = verify_full(name, n, &t) };
}

const OP_SEARCH: u8 = 0;
const OP_POINT: u8 = 1;
const OP_NEAR1: u8 = 2;
const OP_NEAR8: u8 = 3;
const OP_INSERT: u8 = 4;
const OP_REMOVE: u8 = 5;

// mixed: a read-heavy stream of 2n operations on a small tree that stays in
// the CPU caches (m = n / 16 entries, the same density of queries): 40%
// small-window searches, 20% point queries, 15% nearest with k = 1, 5%
// nearest with k = 8, 10% inserts of new entries and 10% removals of random
// entries. The driver keeps the indexes of the live entries in an array to
// choose what to remove.
fn case_mixed(name: []const u8, n: u64) Result {
    const m: u64 = @max(1, n / 16);
    const count: u64 = 2 * n;
    var d = Rects.init(m + count); // entries m .. m + count - 1 are inserted by the stream
    defer d.deinit();
    gen_entries(&d, 0, m + count);
    const op = newSlice(u8, count);
    defer alloc.free(op);
    const q = newSlice(i32, 5 * count);
    defer alloc.free(q);
    const live = newSlice(u64, m + count);
    defer alloc.free(live);
    for (0..m) |i| live[i] = i;
    var nlive: u64 = m;
    var added: u64 = m;
    const s = side_for(2, m);
    for (0..count) |j| {
        const r = rnd(17, j);
        const p = r % 100;
        const x = q[5 * j ..][0..5];
        if (p < 40) {
            op[j] = OP_SEARCH;
            make_window(r >> 8, s, x);
        } else if (p < 60) {
            op[j] = OP_POINT;
            stab_point(r >> 8, &d, m, x);
        } else if (p < 80) {
            var px: i64 = 0;
            var py: i64 = 0;
            sample_point(r >> 8, &px, &py);
            op[j] = if (p < 75) OP_NEAR1 else OP_NEAR8;
            x[0] = @intCast(px);
            x[2] = @intCast(px);
            x[1] = @intCast(py);
            x[3] = @intCast(py);
        } else if (p < 90 or nlive == 0) {
            op[j] = OP_INSERT;
            const e = added;
            added += 1;
            x[0] = d.x0[e];
            x[1] = d.y0[e];
            x[2] = d.x1[e];
            x[3] = d.y1[e];
            x[4] = d.id[e];
            live[nlive] = e;
            nlive += 1;
        } else {
            op[j] = OP_REMOVE;
            const at = (r >> 8) % nlive;
            const e = live[at];
            x[0] = d.x0[e];
            x[1] = d.y0[e];
            x[2] = d.x1[e];
            x[3] = d.y1[e];
            x[4] = d.id[e];
            nlive -= 1;
            live[at] = live[nlive];
        }
    }
    var t = RTree.init(alloc);
    defer t.deinit();
    insert_all(&t, &d, m);
    const cap: u64 = m + count + 16;
    const out = newSlice(i32, cap);
    defer alloc.free(out);
    var lo: u32 = 0;
    var hi: u32 = 0;
    const t0 = now_ns();
    for (0..count) |j| {
        const x = q[5 * j ..][0..5];
        switch (op[j]) {
            OP_SEARCH, OP_POINT => {
                const got: u64 = t.search(x[0], x[1], x[2], x[3], out);
                if (got > cap) fail(name, n, "search() reports more matches than the tree holds", .{});
                take_set(&lo, &hi, j, out, got);
            },
            OP_NEAR1, OP_NEAR8 => {
                const c: u64 = t.nearest(x[0], x[1], if (op[j] == OP_NEAR1) 1 else 8, out) catch oom();
                take_list(&lo, &hi, j, out, c);
            },
            OP_INSERT => t.insert(x[0], x[1], x[2], x[3], x[4]) catch oom(),
            else => {
                const ok = t.remove(x[0], x[1], x[2], x[3], x[4]) catch oom();
                lo +%= if (ok) @as(u32, @truncate(j)) else 1;
            },
        }
    }
    const ns = now_ns() - t0;
    return .{ .ops = count, .ns = ns, .checksum = halves(lo, hi), .verify = verify_full(name, n, &t) };
}

// ------------------------------------------------------------------- main

const CASES = [_][]const u8{
    "insert_random", "insert_sorted", "search_small", "search_large", "search_miss",
    "point",         "nearest",       "remove",       "move",         "mixed",
};

fn run_case(name: []const u8, n: u64) Result {
    const eq = std.mem.eql;
    if (eq(u8, name, "insert_random")) return case_insert(name, n, false);
    if (eq(u8, name, "insert_sorted")) return case_insert(name, n, true);
    if (eq(u8, name, "search_small")) return case_search(name, n, Q_SMALL);
    if (eq(u8, name, "search_large")) return case_search(name, n, Q_LARGE);
    if (eq(u8, name, "search_miss")) return case_search(name, n, Q_MISS);
    if (eq(u8, name, "point")) return case_search(name, n, Q_POINT);
    if (eq(u8, name, "nearest")) return case_nearest(name, n);
    if (eq(u8, name, "remove")) return case_remove(name, n);
    if (eq(u8, name, "move")) return case_move(name, n);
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
