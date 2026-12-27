// Hash map benchmark driver (Zig). This is a line-for-line port of the
// canonical driver, lang/cpp/driver.cpp, and must produce identical "checksum"
// and "verify" values for a correct hash map. Targets Zig 0.17.0 (uses the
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
//   setup   (untimed)  build the workload arrays and, if needed, the map
//   timed   (timed)    a tight loop of map operations; results are summed
//                      into "checksum" (wrapping u64 arithmetic). A few
//                      cases run it in several rounds and add the times up;
//                      the work between rounds (refilling the map) is untimed
//   verify  (untimed)  inspect the map; results are hashed into "verify"

const std = @import("std");
const HashMap = @import("hashmap.zig").HashMap;

const Io = std.Io;

const I64_MIN: i64 = std.math.minInt(i64);
const I64_MAX: i64 = std.math.maxInt(i64);

// All driver-side allocations, and the map's, use the C allocator (libc is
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

// The smallest capacity (a power of two, at least 16) whose load factor stays
// at or below 7/8 with `entries` entries.
fn min_capacity(entries: u64) u64 {
    var c: u64 = 16;
    while (entries * 8 > c * 7) c *= 2;
    return c;
}

// capacity() must be a power of two of at least 16, must respect the maximum
// load factor of 7/8, and must not exceed twice the smallest capacity that
// fits `max_keys` entries, where `max_keys` is an upper bound on the number
// of entries the map can ever have held in this case.
fn check_capacity(case_name: []const u8, n: u64, len: u64, cap: u64, max_keys: u64) void {
    if (cap < 16 or (cap & (cap - 1)) != 0) {
        fail(case_name, n, "capacity() = {d} is not a power of two of at least 16", .{cap});
    }
    if (len *% 8 > cap *% 7) {
        fail(case_name, n, "load factor above 7/8: len() = {d} with capacity() = {d}", .{ len, cap });
    }
    const limit = 2 * min_capacity(max_keys);
    if (cap > limit) {
        fail(case_name, n, "capacity() = {d} but a map that has held at most {d} entries may have a capacity of at most {d}", .{ cap, max_keys, limit });
    }
}

const EDGE_KEYS = [5]i64{ 0, -1, 1, I64_MIN, I64_MAX };

// Hash the observable state of the map: its length, a full scan (hashed
// independently of the order the entries come in), some point lookups, and
// the behaviour of a few special keys. The map is left as it was found.
fn verify_full(case_name: []const u8, n: u64, m: *HashMap, max_keys: u64) u64 {
    var h: u64 = FOLD_INIT;
    const len: u64 = m.len();
    fold(&h, len);
    check_capacity(case_name, n, len, m.capacity(), max_keys);

    const bk = newSlice(i64, len + 1);
    defer alloc.free(bk);
    const bv = newSlice(i64, len + 1);
    defer alloc.free(bv);
    const c: u64 = m.scan(bk, bv);
    fold(&h, c);
    var sum: u64 = 0;
    var xr: u64 = 0;
    for (0..c) |i| {
        const e = mix64(asU(bk[i]) ^ mix64(asU(bv[i])));
        sum +%= e;
        xr ^= e;
    }
    fold(&h, sum);
    fold(&h, xr);

    for (0..64) |j| {
        const k = key_at(rnd(101, j) % (2 * n));
        const v = m.get(k);
        fold(&h, if (v != null) 1 else 0);
        fold(&h, if (v) |x| asU(x) else 0);
    }

    for (0..5) |j| {
        const k = EDGE_KEYS[j];
        var v = m.get(k);
        fold(&h, if (v != null) 1 else 0);
        fold(&h, if (v) |x| asU(x) else 0);
        if (v != null) continue; // already an entry: leave it alone
        fold(&h, if (m.insert(k, 7) catch oom()) 1 else 0); // new key
        v = m.get(k);
        fold(&h, if (v) |x| asU(x) else 0);
        fold(&h, if (m.insert(k, 9) catch oom()) 1 else 0); // replaces the value
        v = m.get(k);
        fold(&h, if (v) |x| asU(x) else 0);
        fold(&h, m.len());
        fold(&h, if (m.remove(k)) 1 else 0);
        fold(&h, if (m.remove(k)) 1 else 0); // already removed
        v = m.get(k);
        fold(&h, if (v != null) 1 else 0);
    }
    fold(&h, m.len());
    return h;
}

// Insert key_at(0..count) with their initial values (untimed setup).
fn fill(m: *HashMap, count: u64) void {
    for (0..count) |i| {
        const k = key_at(i);
        _ = m.insert(k, val_of(k)) catch oom();
    }
}

const Result = struct {
    ops: u64,
    ns: u64,
    checksum: u64,
    verify: u64,
};

// ------------------------------------------------------------------ cases

// insert: 2 rounds of n inserts of new keys into an empty map, growing it
// from 16 slots. Each round builds a new map; the previous one is destroyed
// outside the timed region.
fn case_insert(name: []const u8, n: u64) Result {
    const rounds: u64 = 2;
    const ks = newSlice(i64, n);
    defer alloc.free(ks);
    const vs = newSlice(i64, n);
    defer alloc.free(vs);
    for (0..n) |i| {
        ks[i] = key_at(i);
        vs[i] = val_of(ks[i]);
    }
    var acc: u64 = 0;
    var ns: u64 = 0;
    var h: u64 = FOLD_INIT;
    for (0..rounds) |round| {
        var m = HashMap.init(alloc);
        defer m.deinit();
        const t0 = now_ns();
        for (0..n) |i| {
            acc +%= if (m.insert(ks[i], vs[i]) catch oom()) 1 else 0;
        }
        ns += now_ns() - t0;
        fold(&h, m.len());
        fold(&h, m.capacity());
        if (round + 1 == rounds) fold(&h, verify_full(name, n, &m, n));
    }
    return .{ .ops = rounds * n, .ns = ns, .checksum = acc, .verify = h };
}

// update: 6 passes of n inserts that each replace the value of a key that is
// already present.
fn case_update(name: []const u8, n: u64) Result {
    const passes: u64 = 6;
    var m = HashMap.init(alloc);
    defer m.deinit();
    fill(&m, n);
    const ks = newSlice(i64, n);
    defer alloc.free(ks);
    const vs = newSlice(i64, n);
    defer alloc.free(vs);
    for (0..n) |j| {
        const r = rnd(2, j);
        ks[j] = key_at(r % n);
        vs[j] = asI(mix64(r) | 1);
    }
    var acc: u64 = 0;
    const t0 = now_ns();
    for (0..passes) |_| {
        for (0..n) |j| {
            acc +%= if (m.insert(ks[j], vs[j]) catch oom()) 1 else 0;
        }
    }
    const ns = now_ns() - t0;
    return .{ .ops = passes * n, .ns = ns, .checksum = acc, .verify = verify_full(name, n, &m, n) };
}

// get_hit:  8 passes of n lookups of keys that are present, in random order.
// get_miss: 4 passes of n lookups of keys that are absent.
fn case_get(name: []const u8, n: u64, hit: bool) Result {
    const passes: u64 = if (hit) 8 else 4;
    var m = HashMap.init(alloc);
    defer m.deinit();
    fill(&m, n);
    const q = newSlice(i64, n);
    defer alloc.free(q);
    for (0..n) |j| {
        q[j] = if (hit) key_at(rnd(3, j) % n) else key_at(n + j);
    }
    var acc: u64 = 0;
    const t0 = now_ns();
    for (0..passes) |_| {
        for (0..n) |j| {
            if (m.get(q[j])) |v| {
                acc +%= asU(v) +% 1;
            }
        }
    }
    const ns = now_ns() - t0;
    return .{ .ops = passes * n, .ns = ns, .checksum = acc, .verify = verify_full(name, n, &m, n) };
}

// get_dense: n lookups, half of present and half of absent keys, on a map
// filled to just under the maximum load factor for its capacity.
fn case_get_dense(name: []const u8, n: u64) Result {
    const count: u64 = min_capacity(n) * 7 / 8 - 2;
    var m = HashMap.init(alloc);
    defer m.deinit();
    fill(&m, count);
    const q = newSlice(i64, n);
    defer alloc.free(q);
    for (0..n) |j| {
        const r = rnd(7, j);
        q[j] = if ((r & 1) != 0) key_at((r >> 8) % count) else key_at(count + j);
    }
    var acc: u64 = 0;
    const t0 = now_ns();
    for (0..n) |j| {
        if (m.get(q[j])) |v| {
            acc +%= asU(v) +% 1;
        }
    }
    const ns = now_ns() - t0;
    return .{ .ops = n, .ns = ns, .checksum = acc, .verify = verify_full(name, n, &m, count) };
}

// scan: 80 full scans of a map of n entries.
fn case_scan(name: []const u8, n: u64) Result {
    var m = HashMap.init(alloc);
    defer m.deinit();
    fill(&m, n);
    const scans: u64 = 80;
    const bk = newSlice(i64, n);
    defer alloc.free(bk);
    const bv = newSlice(i64, n);
    defer alloc.free(bv);
    var acc: u64 = 0;
    const t0 = now_ns();
    for (0..scans) |_| {
        const c: u64 = m.scan(bk, bv);
        acc +%= c;
        for (0..c) |x| {
            acc +%= asU(bk[x]) +% asU(bv[x]);
        }
    }
    const ns = now_ns() - t0;
    return .{ .ops = scans, .ns = ns, .checksum = acc, .verify = verify_full(name, n, &m, n) };
}

// delete_half: 4 rounds that each remove half of the keys of a map of n keys.
// Between rounds the removed keys are inserted again (untimed).
fn case_delete_half(name: []const u8, n: u64) Result {
    const rounds: u64 = 4;
    var m = HashMap.init(alloc);
    defer m.deinit();
    fill(&m, n);
    const count = n / 2;
    const d = newSlice(i64, count);
    defer alloc.free(d);
    const dv = newSlice(i64, count);
    defer alloc.free(dv);
    for (0..count) |j| {
        d[j] = key_at(2 * j + 1);
        dv[j] = val_of(d[j]);
    }
    var acc: u64 = 0;
    var ns: u64 = 0;
    for (0..rounds) |round| {
        if (round > 0) { // put the removed keys back (untimed)
            for (0..count) |j| _ = m.insert(d[j], dv[j]) catch oom();
        }
        const t0 = now_ns();
        for (0..count) |j| {
            acc +%= if (m.remove(d[j])) 1 else 0;
        }
        ns += now_ns() - t0;
    }

    var h = verify_full(name, n, &m, n);
    for (0..n) |i| { // removed keys are gone, the rest remain
        const v = m.get(key_at(i));
        fold(&h, if (v != null) 1 else 0);
        fold(&h, if (v) |x| asU(x) else 0);
    }
    for (0..16) |j| { // removing keys that were never present
        fold(&h, if (m.remove(key_at(n + j))) 1 else 0);
    }
    if (n >= 2) fold(&h, if (m.remove(key_at(1))) 1 else 0); // already removed
    fold(&h, m.len());
    return .{ .ops = rounds * count, .ns = ns, .checksum = acc, .verify = h };
}

// delete_all: 3 rounds that each remove every key of a map of n keys, in an
// order unrelated to the order of insertion, leaving an empty map that must
// still be usable. The map is filled before each round (untimed): the first
// time from new, after that by refilling the emptied map.
fn case_delete_all(name: []const u8, n: u64) Result {
    const rounds: u64 = 3;
    var m = HashMap.init(alloc);
    defer m.deinit();
    const ks = newSlice(i64, n);
    defer alloc.free(ks);
    const vs = newSlice(i64, n);
    defer alloc.free(vs);
    const d = newSlice(i64, n);
    defer alloc.free(d);
    for (0..n) |i| {
        ks[i] = key_at(i);
        vs[i] = val_of(ks[i]);
    }
    for (0..n) |j| d[j] = ks[(@as(u64, j) *% 1000000007) % n];
    var acc: u64 = 0;
    var ns: u64 = 0;
    for (0..rounds) |_| {
        for (0..n) |i| _ = m.insert(ks[i], vs[i]) catch oom(); // (re)fill, untimed
        const t0 = now_ns();
        for (0..n) |j| {
            acc +%= if (m.remove(d[j])) 1 else 0;
        }
        ns += now_ns() - t0;
    }

    var h = verify_full(name, n, &m, n);
    const again = @min(n, 100); // an emptied map must be usable again
    for (0..again) |i| {
        const k = key_at(i);
        fold(&h, if (m.insert(k, val_of(k)) catch oom()) 1 else 0);
    }
    fold(&h, verify_full(name, n, &m, n));
    return .{ .ops = rounds * n, .ns = ns, .checksum = acc, .verify = h };
}

const OP_GET: u8 = 0;
const OP_INSERT: u8 = 1;
const OP_REMOVE: u8 = 2;

// Run a precomputed operation stream; shared by `mixed` and `churn`.
inline fn run_ops(m: *HashMap, op: []const u8, a: []const i64, b: []const i64) u64 {
    var acc: u64 = 0;
    const n = op.len;
    for (0..n) |j| {
        switch (op[j]) {
            OP_GET => {
                if (m.get(a[j])) |v| acc +%= asU(v) +% 1;
            },
            OP_INSERT => {
                acc +%= if (m.insert(a[j], b[j]) catch oom()) 1 else 0;
            },
            else => {
                acc +%= if (m.remove(a[j])) 1 else 0;
            },
        }
    }
    return acc;
}

// mixed: 4 passes over a stream of n operations on a map of n keys: 70% get,
// 15% insert, 15% remove. Keys are drawn from a domain of 2n keys, half of
// which start out present. Each pass starts from the map the previous one
// left behind.
fn case_mixed(name: []const u8, n: u64) Result {
    const passes: u64 = 4;
    var m = HashMap.init(alloc);
    defer m.deinit();
    fill(&m, n);
    const op = newSlice(u8, n);
    defer alloc.free(op);
    const a = newSlice(i64, n);
    defer alloc.free(a);
    const b = newSlice(i64, n);
    defer alloc.free(b);
    for (0..n) |j| {
        const r = rnd(9, j);
        const p = r % 100;
        a[j] = key_at((r >> 8) % (2 * n));
        if (p < 70) {
            op[j] = OP_GET;
            b[j] = 0;
        } else if (p < 85) {
            op[j] = OP_INSERT;
            b[j] = asI(mix64(r) | 1);
        } else {
            op[j] = OP_REMOVE;
            b[j] = 0;
        }
    }
    var acc: u64 = 0;
    const t0 = now_ns();
    for (0..passes) |_| {
        acc +%= run_ops(&m, op, a, b);
    }
    const ns = now_ns() - t0;
    return .{ .ops = passes * n, .ns = ns, .checksum = acc, .verify = verify_full(name, n, &m, 2 * n) };
}

// churn: 2 passes over a stream of 2n write-heavy operations on an initially
// empty map, over a domain of n/4 keys. The stream alternates between growing
// phases (75% insert, 5% remove) and shrinking phases (5% insert, 75% remove);
// the rest is get. The second pass starts from the map the first left behind.
fn case_churn(name: []const u8, n: u64) Result {
    const passes: u64 = 2;
    var m = HashMap.init(alloc);
    defer m.deinit();
    const domain: u64 = @max(1, n / 4);
    const count: u64 = 2 * n;
    const op = newSlice(u8, count);
    defer alloc.free(op);
    const a = newSlice(i64, count);
    defer alloc.free(a);
    const b = newSlice(i64, count);
    defer alloc.free(b);
    for (0..count) |j| {
        const r = rnd(10, j);
        const p = r % 100;
        const grow = ((j * 8 / count) % 2) == 0;
        const insert_below: u64 = if (grow) 75 else 5;
        a[j] = key_at((r >> 8) % domain);
        if (p < insert_below) {
            op[j] = OP_INSERT;
            b[j] = asI(mix64(r) | 1);
        } else if (p < 80) {
            op[j] = OP_REMOVE;
            b[j] = 0;
        } else {
            op[j] = OP_GET;
            b[j] = 0;
        }
    }
    var acc: u64 = 0;
    const t0 = now_ns();
    for (0..passes) |_| {
        acc +%= run_ops(&m, op, a, b);
    }
    const ns = now_ns() - t0;
    return .{ .ops = passes * count, .ns = ns, .checksum = acc, .verify = verify_full(name, n, &m, domain) };
}

// ------------------------------------------------------------------- main

const CASES = [_][]const u8{
    "insert", "update",      "get_hit",    "get_miss", "get_dense",
    "scan",   "delete_half", "delete_all", "mixed",    "churn",
};

fn run_case(name: []const u8, n: u64) Result {
    const eq = std.mem.eql;
    if (eq(u8, name, "insert")) return case_insert(name, n);
    if (eq(u8, name, "update")) return case_update(name, n);
    if (eq(u8, name, "get_hit")) return case_get(name, n, true);
    if (eq(u8, name, "get_miss")) return case_get(name, n, false);
    if (eq(u8, name, "get_dense")) return case_get_dense(name, n);
    if (eq(u8, name, "scan")) return case_scan(name, n);
    if (eq(u8, name, "delete_half")) return case_delete_half(name, n);
    if (eq(u8, name, "delete_all")) return case_delete_all(name, n);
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
