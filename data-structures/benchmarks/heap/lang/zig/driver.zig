// Binary heap benchmark driver (Zig). This is a line-for-line port of the
// canonical driver, lang/cpp/driver.cpp, and must produce identical "checksum"
// and "verify" values for a correct heap. Targets Zig 0.17.0 (uses the
// `std.process.Init` main signature and the `std.Io` interface for the clock
// and stdout/stderr).
//
// usage: driver <case|all> <n> <reps> <warmup>
//
// For each repetition of each case, prints one JSON line:
//   {"case":"pop_all","n":1000,"rep":0,"warmup":true,"ops":1000,
//    "ns":12345,"checksum":"...","verify":"..."}
//
// Each repetition has three parts:
//   setup   (untimed)  build the workload arrays and, if needed, the heap
//   timed   (timed)    a tight loop of heap operations; results are combined
//                      into "checksum" (wrapping u64 arithmetic). A few cases
//                      run it in several rounds and add the times up; the
//                      work between rounds is untimed
//   verify  (untimed)  inspect the heap; results are hashed into "verify"
//
// The timed loops only read precomputed arrays and combine what the heap
// returns; they never compute a workload value from a returned entry.

const std = @import("std");
const heap_mod = @import("heap.zig");
const Heap = heap_mod.Heap;
const Entry = heap_mod.Entry;

const Io = std.Io;

const I64_MIN: i64 = std.math.minInt(i64);
const I64_MAX: i64 = std.math.maxInt(i64);

// All driver-side allocations, and the heap's, use the C allocator (libc is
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

// The value that goes with a key.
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

// Combine the j-th entry a timed loop received into its checksum. The sum
// depends on which entry arrived at which step, and has no dependency chain.
inline fn take(acc: *u64, j: u64, key: i64, value: i64) void {
    acc.* +%= (asU(key) ^ j) +% (asU(value) ^ (j << 32));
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

// Operations that may grow the heap return an error union; the C++ driver
// would throw std::bad_alloc.
fn oom() noreturn {
    @branchHint(.cold);
    @panic("out of memory");
}

// Driver-side array allocation (untimed).
fn newSlice(comptime T: type, n: usize) []T {
    return alloc.alloc(T, n) catch oom();
}

inline fn entry_less(ak: i64, av: i64, bk: i64, bv: i64) bool {
    return ak < bk or (ak == bk and av < bv);
}

// Entries pushed during verification: extreme keys and values, equal keys
// with different values, and one entry twice.
const EDGE = [8][2]i64{
    .{ I64_MIN, 5 },  .{ I64_MAX, 0 },       .{ I64_MIN, -5 },      .{ 0, 0 },
    .{ I64_MIN, -5 }, .{ -1, I64_MIN }, .{ I64_MAX, I64_MAX }, .{ I64_MIN, I64_MIN },
};

// Hash the observable state of the heap. Checks the heap property at every
// position through slot(), hashes the contents independently of their
// layout, then pushes a few special entries and pops the smallest entries.
// The heap is modified: this is the last thing a case does with it.
fn verify_full(case_name: []const u8, n: u64, hp: *Heap) u64 {
    var h: u64 = FOLD_INIT;
    const len: u64 = hp.len();
    fold(&h, len);

    const bk = newSlice(i64, len);
    defer alloc.free(bk);
    const bv = newSlice(i64, len);
    defer alloc.free(bv);
    for (0..len) |i| {
        const e = hp.slot(i);
        bk[i] = e.key;
        bv[i] = e.value;
    }
    var sum: u64 = 0;
    var xr: u64 = 0;
    for (0..len) |i| {
        if (i > 0) {
            const p = (i - 1) / 2;
            if (entry_less(bk[i], bv[i], bk[p], bv[p])) {
                fail(case_name, n, "heap property violated: slot({d}) is smaller than its parent slot({d})", .{ i, p });
            }
        }
        const e = mix64(asU(bk[i]) ^ mix64(asU(bv[i])));
        sum +%= e;
        xr ^= e;
    }
    fold(&h, sum);
    fold(&h, xr);

    var t: ?Entry = hp.peek();
    fold(&h, if (t != null) 1 else 0);
    if (t) |x| {
        fold(&h, asU(x.key));
        fold(&h, asU(x.value));
    }

    for (0..8) |j| hp.push(EDGE[j][0], EDGE[j][1]) catch oom();
    fold(&h, hp.len());
    t = hp.peek();
    fold(&h, asU(t.?.key));
    fold(&h, asU(t.?.value));

    // The smallest entries, in order.
    const takes: u64 = @min(len + 8, 72);
    for (0..takes) |_| {
        t = hp.pop();
        fold(&h, if (t != null) 1 else 0);
        fold(&h, asU(t.?.key));
        fold(&h, asU(t.?.value));
    }
    fold(&h, hp.len());

    // replace and pushPop, with a new entry that is smaller than everything
    // and one that is larger than everything.
    t = hp.replace(I64_MIN, I64_MIN) catch oom();
    fold(&h, if (t != null) 1 else 0);
    if (t) |x| {
        fold(&h, asU(x.key));
        fold(&h, asU(x.value));
    }
    t = hp.replace(I64_MAX, I64_MAX) catch oom();
    fold(&h, asU(t.?.key));
    fold(&h, asU(t.?.value));
    var e: Entry = hp.pushPop(I64_MIN, I64_MIN);
    fold(&h, asU(e.key));
    fold(&h, asU(e.value));
    e = hp.pushPop(I64_MAX, I64_MAX);
    fold(&h, asU(e.key));
    fold(&h, asU(e.value));
    fold(&h, hp.len());

    if (len + 8 <= 72) { // small heap: empty it completely
        while (hp.pop()) |x| {
            fold(&h, asU(x.key));
            fold(&h, asU(x.value));
        }
        fold(&h, hp.len());
        t = hp.peek();
        fold(&h, if (t != null) 1 else 0);
        t = hp.pop();
        fold(&h, if (t != null) 1 else 0);
        e = hp.pushPop(3, 4); // on an empty heap: returns the new entry
        fold(&h, asU(e.key));
        fold(&h, asU(e.value));
        fold(&h, hp.len());
        t = hp.replace(1, 2) catch oom(); // on an empty heap: adds the entry
        fold(&h, if (t != null) 1 else 0);
        hp.push(1, 1) catch oom();
        t = hp.pop();
        fold(&h, asU(t.?.key));
        fold(&h, asU(t.?.value));
        fold(&h, hp.len());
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

// push_random:     8 rounds of n pushes of random keys into an empty heap.
// push_descending: 6 rounds of n pushes of descending keys, so that every
//                  new entry travels all the way up to the root.
// Each round builds a new heap; the previous one is destroyed outside the
// timed region.
fn case_push(name: []const u8, n: u64, descending: bool) Result {
    const rounds: u64 = if (descending) 6 else 8;
    const ks = newSlice(i64, n);
    defer alloc.free(ks);
    const vs = newSlice(i64, n);
    defer alloc.free(vs);
    for (0..n) |i| {
        ks[i] = if (descending) asI(2 *% (n - i)) else key_at(i);
        vs[i] = val_of(ks[i]);
    }
    var acc: u64 = 0;
    var ns: u64 = 0;
    var h: u64 = FOLD_INIT;
    for (0..rounds) |round| {
        var hp = Heap.init(alloc);
        defer hp.deinit();
        const t0 = now_ns();
        for (0..n) |i| {
            hp.push(ks[i], vs[i]) catch oom();
        }
        ns += now_ns() - t0;
        acc +%= hp.len();
        const t = hp.peek();
        fold(&h, asU(t.?.key));
        fold(&h, asU(t.?.value));
        if (round + 1 == rounds) fold(&h, verify_full(name, n, &hp));
    }
    return .{ .ops = rounds * n, .ns = ns, .checksum = acc, .verify = h };
}

// build: 12 rounds that each build a heap of n entries from arrays in random
// order.
fn case_build(name: []const u8, n: u64) Result {
    const rounds: u64 = 12;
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
        const t0 = now_ns();
        var hp = Heap.build(alloc, ks, vs) catch oom();
        ns += now_ns() - t0;
        defer hp.deinit();
        acc +%= hp.len();
        const t = hp.peek();
        fold(&h, asU(t.?.key));
        fold(&h, asU(t.?.value));
        if (round + 1 == rounds) fold(&h, verify_full(name, n, &hp));
    }
    return .{ .ops = rounds * n, .ns = ns, .checksum = acc, .verify = h };
}

// pop_all: pop every entry of a heap of n entries (the second half of a heap
// sort), leaving an empty heap that must still be usable.
fn case_pop_all(name: []const u8, n: u64) Result {
    const ks = newSlice(i64, n);
    defer alloc.free(ks);
    const vs = newSlice(i64, n);
    defer alloc.free(vs);
    for (0..n) |i| {
        ks[i] = key_at(i);
        vs[i] = val_of(ks[i]);
    }
    var hp = Heap.build(alloc, ks, vs) catch oom();
    defer hp.deinit();
    var acc: u64 = 0;
    const t0 = now_ns();
    for (0..n) |j| {
        const e = hp.pop();
        take(&acc, j, e.?.key, e.?.value);
    }
    const ns = now_ns() - t0;
    return .{ .ops = n, .ns = ns, .checksum = acc, .verify = verify_full(name, n, &hp) };
}

// hold:    n times, pop the smallest entry and push a new one (the "hold"
//          model of a simulation's event queue), on a heap of n entries.
// replace: the same workload with one replace() per step.
// Step j adds an entry whose key lies a random distance above (j + 1) * 4096,
// which is roughly where the smallest key is by then.
fn case_hold(name: []const u8, n: u64, use_replace: bool) Result {
    const step: u64 = 4096;
    const span: u64 = n *% step; // the initial keys are spread over [0, span)
    const ahead: u64 = span / 8 + 1; // new keys land in the lowest eighth of that
    const ks = newSlice(i64, n);
    defer alloc.free(ks);
    const vs = newSlice(i64, n);
    defer alloc.free(vs);
    const nk = newSlice(i64, n);
    defer alloc.free(nk);
    const nv = newSlice(i64, n);
    defer alloc.free(nv);
    for (0..n) |i| {
        const r = rnd(4, i);
        ks[i] = asI(r % span);
        vs[i] = asI(mix64(r) | 1);
    }
    for (0..n) |j| {
        const r = rnd(5, j);
        nk[j] = asI((@as(u64, j) +% 1) *% step +% r % ahead);
        nv[j] = asI(mix64(r) | 1);
    }
    var hp = Heap.build(alloc, ks, vs) catch oom();
    defer hp.deinit();
    var acc: u64 = 0;
    const t0 = now_ns();
    if (use_replace) {
        for (0..n) |j| {
            const e = hp.replace(nk[j], nv[j]) catch oom();
            take(&acc, j, e.?.key, e.?.value);
        }
    } else {
        for (0..n) |j| {
            const e = hp.pop();
            take(&acc, j, e.?.key, e.?.value);
            hp.push(nk[j], nv[j]) catch oom();
        }
    }
    const ns = now_ns() - t0;
    return .{ .ops = n, .ns = ns, .checksum = acc, .verify = verify_full(name, n, &hp) };
}

// merge: a k-way merge of k = min(n, 4096) sorted runs holding 4n entries in
// total. The heap holds the next entry of every run, with the run's number
// as its value. Each step looks at the smallest entry and replaces it with
// the next entry of the same run, or pops it when that run is used up. The
// heap stays small enough for the CPU caches.
fn case_merge(name: []const u8, n: u64) Result {
    const k: u64 = @min(n, 4096);
    const per: u64 = 4 * n / k; // entries per run
    // Run r is rk[r * per .. (r + 1) * per), ascending.
    const rk = newSlice(i64, k * per);
    defer alloc.free(rk);
    const pos = newSlice(u64, k);
    defer alloc.free(pos);
    const end = newSlice(u64, k);
    defer alloc.free(end);
    var hp = Heap.init(alloc);
    defer hp.deinit();
    for (0..k) |r| {
        var key: u64 = rnd(6, r) % 1024;
        for (0..per) |i| {
            rk[r * per + i] = asI(key);
            key +%= rnd(7, r * per + i) % 1024 + 1;
        }
        hp.push(rk[r * per], asI(r)) catch oom(); // the run's first entry
        pos[r] = r * per + 1;
        end[r] = (r + 1) * per;
    }
    const count: u64 = k * per;
    var acc: u64 = 0;
    const t0 = now_ns();
    for (0..count) |j| {
        const t = hp.peek();
        const r: u64 = asU(t.?.value);
        var e: ?Entry = undefined;
        if (pos[r] < end[r]) {
            e = hp.replace(rk[pos[r]], asI(r)) catch oom();
            pos[r] += 1;
        } else {
            e = hp.pop();
        }
        take(&acc, j, e.?.key, e.?.value);
    }
    const ns = now_ns() - t0;
    return .{ .ops = count, .ns = ns, .checksum = acc, .verify = verify_full(name, n, &hp) };
}

// top_k: keep the k = max(1, n / 4) largest of a stream of 4n random
// entries: push the first k, then pushPop each of the others, which drops
// the smallest of the k + 1.
fn case_top_k(name: []const u8, n: u64) Result {
    const k: u64 = @max(1, n / 4);
    const count: u64 = 4 * n;
    const ks = newSlice(i64, count);
    defer alloc.free(ks);
    const vs = newSlice(i64, count);
    defer alloc.free(vs);
    for (0..count) |j| {
        ks[j] = key_at(j);
        vs[j] = val_of(ks[j]);
    }
    var hp = Heap.init(alloc);
    defer hp.deinit();
    var acc: u64 = 0;
    const t0 = now_ns();
    for (0..k) |j| {
        hp.push(ks[j], vs[j]) catch oom();
    }
    for (k..count) |j| {
        const e = hp.pushPop(ks[j], vs[j]);
        take(&acc, j, e.key, e.value);
    }
    const ns = now_ns() - t0;
    return .{ .ops = count, .ns = ns, .checksum = acc, .verify = verify_full(name, n, &hp) };
}

// sort_blocks: 2 passes that sort the n entries in blocks of 1024: push a
// block, pop it all, then the next block, on one heap that is emptied again
// and again and stays inside the CPU caches.
fn case_sort_blocks(name: []const u8, n: u64) Result {
    const passes: u64 = 2;
    const block: u64 = 1024;
    const ks = newSlice(i64, n);
    defer alloc.free(ks);
    const vs = newSlice(i64, n);
    defer alloc.free(vs);
    for (0..n) |i| {
        ks[i] = key_at(i);
        vs[i] = val_of(ks[i]);
    }
    var hp = Heap.init(alloc);
    defer hp.deinit();
    var acc: u64 = 0;
    const t0 = now_ns();
    for (0..passes) |_| {
        var lo: u64 = 0;
        while (lo < n) : (lo += block) {
            const hi: u64 = @min(n, lo + block);
            for (lo..hi) |i| {
                hp.push(ks[i], vs[i]) catch oom();
            }
            for (lo..hi) |i| {
                const e = hp.pop();
                take(&acc, i, e.?.key, e.?.value);
            }
        }
    }
    const ns = now_ns() - t0;
    return .{ .ops = passes * 2 * n, .ns = ns, .checksum = acc, .verify = verify_full(name, n, &hp) };
}

const OP_PUSH: u8 = 0;
const OP_POP: u8 = 1;
const OP_PEEK: u8 = 2;

// mixed: a stream of 2n operations on a heap of n entries: 50% push, 40% pop,
// 10% peek. Keys are drawn from a domain of n / 16 values, so many entries
// share a key and are ordered by their values.
fn case_mixed(name: []const u8, n: u64) Result {
    const domain: u64 = n / 16 + 1;
    const count: u64 = 2 * n;
    const ks = newSlice(i64, n);
    defer alloc.free(ks);
    const vs = newSlice(i64, n);
    defer alloc.free(vs);
    for (0..n) |i| {
        const r = rnd(8, i);
        ks[i] = asI(r % domain);
        vs[i] = asI(mix64(r) | 1);
    }
    const op = newSlice(u8, count);
    defer alloc.free(op);
    const a = newSlice(i64, count);
    defer alloc.free(a);
    const b = newSlice(i64, count);
    defer alloc.free(b);
    for (0..count) |j| {
        const r = rnd(9, j);
        const p = r % 100;
        a[j] = asI((r >> 8) % domain);
        b[j] = asI(mix64(r) | 1);
        op[j] = if (p < 50) OP_PUSH else if (p < 90) OP_POP else OP_PEEK;
    }
    var hp = Heap.build(alloc, ks, vs) catch oom();
    defer hp.deinit();
    var acc: u64 = 0;
    const t0 = now_ns();
    for (0..count) |j| {
        switch (op[j]) {
            OP_PUSH => hp.push(a[j], b[j]) catch oom(),
            OP_POP => {
                if (hp.pop()) |e| take(&acc, j, e.key, e.value);
            },
            else => {
                if (hp.peek()) |e| take(&acc, j, e.key, e.value);
            },
        }
    }
    const ns = now_ns() - t0;
    return .{ .ops = count, .ns = ns, .checksum = acc, .verify = verify_full(name, n, &hp) };
}

// ------------------------------------------------------------------- main

const CASES = [_][]const u8{
    "push_random", "push_descending", "build", "pop_all",     "hold",
    "replace",     "merge",           "top_k", "sort_blocks", "mixed",
};

fn run_case(name: []const u8, n: u64) Result {
    const eq = std.mem.eql;
    if (eq(u8, name, "push_random")) return case_push(name, n, false);
    if (eq(u8, name, "push_descending")) return case_push(name, n, true);
    if (eq(u8, name, "build")) return case_build(name, n);
    if (eq(u8, name, "pop_all")) return case_pop_all(name, n);
    if (eq(u8, name, "hold")) return case_hold(name, n, false);
    if (eq(u8, name, "replace")) return case_hold(name, n, true);
    if (eq(u8, name, "merge")) return case_merge(name, n);
    if (eq(u8, name, "top_k")) return case_top_k(name, n);
    if (eq(u8, name, "sort_blocks")) return case_sort_blocks(name, n);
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
