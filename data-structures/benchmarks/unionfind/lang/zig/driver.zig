// Union-find benchmark driver (Zig). This is a line-for-line port of the
// canonical driver, lang/cpp/driver.cpp, and must produce identical
// "checksum" and "verify" values for a correct union-find. Targets Zig
// 0.17.0 (uses the `std.process.Init` main signature and the `std.Io`
// interface for the clock and stdout/stderr).
//
// usage: driver <case|all> <n> <reps> <warmup>
//
// For each repetition of each case, prints one JSON line:
//   {"case":"random_unions","n":1000,"rep":0,"warmup":true,"ops":2000,
//    "ns":12345,"checksum":"...","verify":"..."}
//
// Each repetition has three parts:
//   setup   (untimed)  build the workload arrays and, if needed, the forest
//   timed   (timed)    a tight loop of union-find operations; results are
//                      summed into "checksum". Most cases run it in several
//                      rounds, each on a new structure, and add the times up;
//                      the work between rounds is untimed
//   verify  (untimed)  inspect the forest; results are hashed into "verify"
//
// Which element represents a set is up to the implementation, so a
// representative never enters a checksum or a hash. Checksums are built from
// what unite() and connected() answer and from set sizes; the partition
// itself is hashed through the smallest element of every element's set.

const std = @import("std");
const UnionFind = @import("unionfind.zig").UnionFind;

const Io = std.Io;

// All driver-side allocations, and the structure's, use the C allocator
// (libc is linked), matching malloc/new in the C++ driver.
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

// The j-th random pair of elements below m (m >= 1) of stream `salt`, both
// taken from one random number: the low 32 bits give a, the high 32 bits b.
inline fn pair_at(salt: u64, j: u64, m: u64, a: *u32, b: *u32) void {
    const r = rnd(salt, j);
    a.* = @intCast((r & 0xFFFFFFFF) % m);
    b.* = @intCast((r >> 32) % m);
}

// Order-sensitive hash step (FNV-1a over 64-bit words).
const FOLD_INIT: u64 = 0xCBF29CE484222325;
inline fn fold(h: *u64, x: u64) void {
    h.* = (h.* ^ x) *% 0x100000001B3;
}

inline fn b2u(b: bool) u64 {
    return if (b) 1 else 0;
}

// What a true answer at step j adds to a checksum: a small weight that
// depends on the step, so the sum records which steps answered true.
inline fn tag(j: u64) u64 {
    return (j & 1023) + 1;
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

// UnionFind.init returns an error union; the C++ driver would throw
// std::bad_alloc.
fn oom() noreturn {
    @branchHint(.cold);
    @panic("out of memory");
}

// Driver-side array allocation (untimed).
fn newSlice(comptime T: type, n: usize) []T {
    return alloc.alloc(T, n) catch oom();
}

fn newUF(n: u32) UnionFind {
    return UnionFind.init(alloc, n) catch oom();
}

// floor(log2(x)) for x >= 1.
inline fn floor_log2(x0: u64) u32 {
    var x = x0;
    var r: u32 = 0;
    while (x > 1) {
        x >>= 1;
        r += 1;
    }
    return r;
}

// A random permutation of 0 .. m-1 (Fisher-Yates over stream `salt`).
fn permutation(p: []u32, m: u64, salt: u64) void {
    for (0..m) |i| p[i] = @intCast(i);
    var i: u64 = m;
    while (i > 1) : (i -= 1) {
        std.mem.swap(u32, &p[i - 1], &p[rnd(salt, i - 1) % i]);
    }
}

// Follow parent() from x up to the root of its tree, which is returned; its
// distance from x is stored in `depth`. Fails if parent() leaves the
// elements, or if the root is more than `cap` steps away (which also stops a
// cycle).
fn walk_root(case_name: []const u8, n: u64, uf: *UnionFind, x: u32, cap: u32, depth: *u32) u32 {
    const m = uf.len();
    var y = x;
    var d: u32 = 0;
    while (true) {
        const p = uf.parent(y);
        if (p == y) break;
        if (p >= m) {
            fail(case_name, n, "parent({d}) = {d} is not an element", .{ y, p });
        }
        d += 1;
        if (d > cap) {
            fail(case_name, n, "following parent() from element {d} does not reach a root within {d} steps; " ++
                "union by size or by rank keeps every tree of {d} elements at most floor(log2({d})) levels deep", .{ x, cap, m, m });
        }
        y = p;
    }
    depth.* = d;
    return y;
}

// The root of x's tree, found through parent() only (no find(), so nothing
// is compressed).
fn root_of(case_name: []const u8, n: u64, uf: *UnionFind, x: u32) u32 {
    var d: u32 = 0;
    return walk_root(case_name, n, uf, x, floor_log2(uf.len()), &d);
}

// Check that find(x) shortens the path of an element x that is `d` >= 2
// levels deep: afterwards x must be at most ceil(d / 2) levels deep (path
// halving and path splitting reach exactly that, full path compression 1).
fn check_shortening(case_name: []const u8, n: u64, uf: *UnionFind, x: u32, d: u32, root: u32) void {
    const f = uf.find(x);
    if (f != root) {
        fail(case_name, n, "find({d}) is not the root reached by following parent()", .{x});
    }
    var d2: u32 = 0;
    _ = walk_root(case_name, n, uf, x, d, &d2);
    if (d2 > (d + 1) / 2) {
        fail(case_name, n, "element {d} was {d} levels deep and is still {d} levels deep after find(); " ++
            "find must shorten the path (full compression, halving or splitting)", .{ x, d, d2 });
    }
}

// Behaviour on fresh structures, independent of the case: the empty and the
// one-element structure, two long chains of unions that build a degenerate
// tree without a union heuristic, and a balanced build of maximal height
// whose deepest element must get closer to the root through find().
fn verify_fresh(case_name: []const u8, n: u64) u64 {
    var h: u64 = FOLD_INIT;
    {
        var e = newUF(0);
        defer e.deinit();
        fold(&h, e.len());
        fold(&h, e.sets());
    }
    {
        var one = newUF(1);
        defer one.deinit();
        fold(&h, one.len());
        fold(&h, one.sets());
        fold(&h, b2u(one.find(0) == 0));
        fold(&h, b2u(one.parent(0) == 0));
        fold(&h, one.setSize(0));
        fold(&h, b2u(one.connected(0, 0)));
        fold(&h, b2u(one.unite(0, 0)));
        fold(&h, one.sets());
    }
    // Chains: unite(i, i + 1) for ascending i, then for descending i. A
    // forest that links without a heuristic (always the first root under the
    // second, or the second under the first, or by element number) turns one
    // of them into a path of 1000 levels.
    const c: u32 = 1000;
    for (0..2) |dir| {
        var ch = newUF(c);
        defer ch.deinit();
        var k: u32 = 0;
        while (k + 1 < c) : (k += 1) {
            const i: u32 = if (dir == 0) k else c - 2 - k;
            fold(&h, b2u(ch.unite(i, i + 1)));
        }
        fold(&h, ch.sets());
        fold(&h, b2u(ch.unite(0, c - 1)));
        fold(&h, b2u(ch.unite(c / 2, c / 3)));
        const cap = floor_log2(c);
        var x: u32 = 0;
        while (x < c) : (x += 1) {
            var d: u32 = 0;
            _ = walk_root(case_name, n, &ch, x, cap, &d);
        }
        fold(&h, ch.setSize(c - 1));
        fold(&h, b2u(ch.connected(0, c - 1)));
        fold(&h, ch.sets());
    }
    // Balanced build of 1024 elements: level by level, unite the roots of
    // the sets {i .. i+s-1} and {i+s .. i+2s-1}. Uniting roots compresses
    // nothing, so union by size or rank builds a tree of exactly 10 levels.
    const b: u32 = 1024;
    var bt = newUF(b);
    defer bt.deinit();
    var s: u32 = 1;
    while (s < b) : (s *= 2) {
        var i: u32 = 0;
        while (i + s < b) : (i += 2 * s) {
            const ra = root_of(case_name, n, &bt, i);
            const rb = root_of(case_name, n, &bt, i + s);
            fold(&h, b2u(bt.unite(ra, rb)));
        }
        fold(&h, bt.sets());
    }
    const cap = floor_log2(b);
    var deep: u32 = 0;
    var dmax: u32 = 0;
    var droot: u32 = 0;
    var x: u32 = 0;
    while (x < b) : (x += 1) {
        var d: u32 = 0;
        const r = walk_root(case_name, n, &bt, x, cap, &d);
        if (d > dmax) {
            dmax = d;
            deep = x;
            droot = r;
        }
    }
    if (dmax >= 2) check_shortening(case_name, n, &bt, deep, dmax, droot);
    fold(&h, bt.setSize(deep));
    fold(&h, b2u(bt.connected(0, b - 1)));
    fold(&h, b2u(bt.unite(b - 1, 0)));
    fold(&h, bt.sets());
    return h;
}

// Hash the observable state of the forest: its size, its number of sets, and
// for every element the smallest element of its set (which describes the
// partition exactly, whatever the representatives are), then set sizes and
// connected() for sampled elements and pairs. Checks that following parent()
// from every element reaches, within floor(log2(size of its set)) steps, the
// root that find() returns; that sets() is the number of roots; that find()
// shortens the longest path; and that setSize() and connected() agree with
// the partition. The forest is modified (find() compresses paths); this is
// the last thing a case does with it.
fn verify_full(case_name: []const u8, n: u64, uf: *UnionFind) u64 {
    var h: u64 = FOLD_INIT;
    const m: u32 = uf.len();
    const s: u32 = uf.sets();
    fold(&h, m);
    fold(&h, s);

    // The tree of every element, through parent() only.
    const cap: u32 = if (m > 0) floor_log2(m) else 0;
    const root = newSlice(u32, m);
    defer alloc.free(root);
    const depth = newSlice(u8, m);
    defer alloc.free(depth);
    var deep: u32 = 0;
    var dmax: u32 = 0;
    var x: u32 = 0;
    while (x < m) : (x += 1) {
        var d: u32 = 0;
        root[x] = walk_root(case_name, n, uf, x, cap, &d);
        depth[x] = @intCast(d);
        if (d > dmax) {
            dmax = d;
            deep = x;
        }
    }
    if (dmax >= 2) check_shortening(case_name, n, uf, deep, dmax, root[deep]);

    // find() returns the root; the number and size of the sets.
    const cnt = newSlice(u32, m); // indexed by root
    defer alloc.free(cnt);
    const low = newSlice(u32, m);
    defer alloc.free(low);
    @memset(cnt, 0);
    @memset(low, 0);
    var roots: u32 = 0;
    x = 0;
    while (x < m) : (x += 1) {
        const f = uf.find(x);
        if (f != root[x]) {
            fail(case_name, n, "find({d}) = {d} is not the root reached by following parent() ({d})", .{ x, f, root[x] });
        }
        if (cnt[f] == 0) {
            low[f] = x;
            roots += 1;
        }
        cnt[f] += 1;
    }
    if (roots != s) {
        fail(case_name, n, "sets() = {d}, but the forest has {d} trees", .{ s, roots });
    }
    x = 0;
    while (x < m) : (x += 1) {
        const r = root[x];
        if ((@as(u64, 1) << @intCast(depth[x])) > cnt[r]) {
            fail(case_name, n, "element {d} is {d} levels deep in a set of {d} elements; union by size or by rank " ++
                "never builds a tree deeper than floor(log2(size of the set))", .{ x, depth[x], cnt[r] });
        }
        fold(&h, low[r]);
    }

    // Sampled set sizes and pairs: a random pair, then an element and the
    // smallest element of its set.
    const samples: u64 = @min(@as(u64, m), 65536);
    for (0..samples) |j| {
        var a: u32 = 0;
        var b: u32 = 0;
        pair_at(11, j, m, &a, &b);
        const sz = uf.setSize(a);
        if (sz != cnt[root[a]]) {
            fail(case_name, n, "set_size({d}) = {d}, but its set has {d} elements", .{ a, sz, cnt[root[a]] });
        }
        fold(&h, sz);
        const c1 = uf.connected(a, b);
        if (c1 != (root[a] == root[b])) {
            fail(case_name, n, "connected({d}, {d}) disagrees with find()", .{ a, b });
        }
        fold(&h, b2u(c1));
        const l = low[root[b]];
        const c2 = uf.connected(l, b);
        if (!c2) {
            fail(case_name, n, "connected({d}, {d}) is false for two elements of one set", .{ l, b });
        }
        fold(&h, l);
    }
    if (m > 0) {
        fold(&h, b2u(uf.connected(0, m - 1)));
        fold(&h, b2u(uf.unite(m - 1, m - 1)));
        fold(&h, uf.sets());
    }
    fold(&h, verify_fresh(case_name, n));
    return h;
}

const Result = struct {
    ops: u64,
    ns: u64,
    checksum: u64,
    verify: u64,
};

// ------------------------------------------------------------------ cases

// random_unions: rounds of n unions of random pairs on n singletons, which
// ends with one giant set and many small ones. Each round starts from a new
// structure, created untimed.
fn case_random_unions(name: []const u8, n: u64) Result {
    const rounds: u64 = 4;
    const ua = newSlice(u32, n);
    defer alloc.free(ua);
    const ub = newSlice(u32, n);
    defer alloc.free(ub);
    for (0..n) |j| pair_at(1, j, n, &ua[j], &ub[j]);
    var acc: u64 = 0;
    var ns: u64 = 0;
    var h: u64 = FOLD_INIT;
    for (0..rounds) |round| {
        var uf = newUF(@intCast(n));
        defer uf.deinit();
        const t0 = now_ns();
        for (0..n) |j| {
            acc +%= if (uf.unite(ua[j], ub[j])) tag(j) else 0;
        }
        ns += now_ns() - t0;
        acc +%= uf.sets();
        if (round + 1 == rounds) fold(&h, verify_full(name, n, &uf));
    }
    return .{ .ops = rounds * n, .ns = ns, .checksum = acc, .verify = h };
}

// chain: rounds of the n - 1 unions unite(i, i + 1), for ascending i in even
// rounds and for descending i in odd rounds. Without a union heuristic, one
// of the two orders builds a single path of n levels.
fn case_chain(name: []const u8, n: u64) Result {
    const rounds: u64 = 28;
    var acc: u64 = 0;
    var ns: u64 = 0;
    var h: u64 = FOLD_INIT;
    for (0..rounds) |round| {
        var uf = newUF(@intCast(n));
        defer uf.deinit();
        const t0 = now_ns();
        if (round % 2 == 0) {
            var i: u64 = 0;
            while (i + 1 < n) : (i += 1) {
                acc +%= if (uf.unite(@intCast(i), @intCast(i + 1))) tag(i) else 0;
            }
        } else {
            var i: u64 = n - 1;
            while (i > 0) : (i -= 1) {
                acc +%= if (uf.unite(@intCast(i - 1), @intCast(i))) tag(i) else 0;
            }
        }
        ns += now_ns() - t0;
        acc +%= uf.sets();
        if (round + 1 == rounds) fold(&h, verify_full(name, n, &uf));
    }
    return .{ .ops = rounds * (n - 1), .ns = ns, .checksum = acc, .verify = h };
}

// pairwise: rounds of balanced merging of the elements taken in a random
// order p. Level by level (s = 1, 2, 4, ...), unite(p[i], p[i + s]) for
// every i that is a multiple of 2s, so sets of size s are merged in pairs:
// n - 1 unions in all, on arbitrary members of the sets, which are scattered
// in memory.
fn case_pairwise(name: []const u8, n: u64) Result {
    const rounds: u64 = 7;
    const p = newSlice(u32, n);
    defer alloc.free(p);
    permutation(p, n, 3);
    var acc: u64 = 0;
    var ns: u64 = 0;
    var h: u64 = FOLD_INIT;
    for (0..rounds) |round| {
        var uf = newUF(@intCast(n));
        defer uf.deinit();
        var k: u64 = 0;
        const t0 = now_ns();
        var s: u64 = 1;
        while (s < n) : (s *= 2) {
            var i: u64 = 0;
            while (i + s < n) : (i += 2 * s) {
                acc +%= if (uf.unite(p[i], p[i + s])) tag(k) else 0;
                k += 1;
            }
        }
        ns += now_ns() - t0;
        acc +%= uf.sets();
        if (round + 1 == rounds) fold(&h, verify_full(name, n, &uf));
    }
    return .{ .ops = rounds * (n - 1), .ns = ns, .checksum = acc, .verify = h };
}

// find_deep: rounds of n finds of random elements on forests built
// (untimed) to be as deep as the union heuristic allows: the elements, in a
// random order p, are merged level by level as in pairwise, but always by
// uniting the roots of the two sets, into sets of up to 2^k elements with
// 2^k < n / 8. Uniting two roots shortens no path, so with union by size or
// rank every set is a tree of exactly k levels, whose nodes are scattered in
// memory. The finds shorten the paths as they go. find() returns
// representatives, which may not enter a checksum: they are stored, and
// afterwards each is checked to be a root and replaced by the smallest
// element of its set.
fn case_find_deep(name: []const u8, n: u64) Result {
    const rounds: u64 = 7;
    const cap: u64 = @max(1, n / 16);
    const p = newSlice(u32, n);
    defer alloc.free(p);
    const q = newSlice(u32, n);
    defer alloc.free(q);
    const r = newSlice(u32, n);
    defer alloc.free(r);
    const cur = newSlice(u32, n);
    defer alloc.free(cur);
    const low = newSlice(u32, n);
    defer alloc.free(low);
    permutation(p, n, 3);
    for (0..n) |j| q[j] = @intCast(rnd(4, j) % n);
    var acc: u64 = 0;
    var ns: u64 = 0;
    var h: u64 = FOLD_INIT;
    for (0..rounds) |round| {
        var uf = newUF(@intCast(n));
        defer uf.deinit();
        // cur[i] is the root of the set that starts at position i of p.
        for (0..n) |i| cur[i] = p[i];
        var s: u64 = 1;
        while (s < cap) : (s *= 2) {
            var i: u64 = 0;
            while (i + s < n) : (i += 2 * s) {
                const ra = cur[i];
                _ = uf.unite(ra, cur[i + s]);
                const nr = uf.parent(ra); // ra itself, or the root it now hangs from
                if (uf.parent(nr) != nr) {
                    fail(name, n, "after uniting two roots, the first is neither a root nor a child of one", .{});
                }
                cur[i] = nr;
            }
        }
        const t0 = now_ns();
        for (0..n) |j| {
            r[j] = uf.find(q[j]);
        }
        ns += now_ns() - t0;
        // The smallest element of every set, indexed by its root.
        var x: u64 = n;
        while (x > 0) : (x -= 1) low[uf.find(@intCast(x - 1))] = @intCast(x - 1);
        for (0..n) |j| {
            if (uf.parent(r[j]) != r[j]) {
                fail(name, n, "find({d}) returned {d}, which is not a root", .{ q[j], r[j] });
            }
            acc +%= low[r[j]] ^ (j & 1023);
        }
        acc +%= uf.sets();
        if (round + 1 == rounds) fold(&h, verify_full(name, n, &uf));
    }
    return .{ .ops = rounds * n, .ns = ns, .checksum = acc, .verify = h };
}

// connected_same:   passes over n connected() queries on a forest of sets of
//                   1024 random elements each; 90% of the pairs are two
//                   elements of the same set, 10% are random.
// connected_random: the same with random pairs, which are almost never in
//                   the same set.
// The forest is built untimed: in each set, every element is united with a
// random earlier element of the set.
fn case_connected(name: []const u8, n: u64, same: bool) Result {
    const passes: u64 = 14;
    const g: u64 = 1024;
    const p = newSlice(u32, n);
    defer alloc.free(p);
    const qa = newSlice(u32, n);
    defer alloc.free(qa);
    const qb = newSlice(u32, n);
    defer alloc.free(qb);
    permutation(p, n, 3);
    var uf = newUF(@intCast(n));
    defer uf.deinit();
    for (0..n) |i| {
        const k: u64 = i % g;
        if (k > 0) _ = uf.unite(p[i], p[i - 1 - rnd(5, i) % k]);
    }
    for (0..n) |j| {
        const x = rnd(6, j);
        if (same and x % 10 != 0) {
            const i: u64 = (x >> 8) % n;
            const g0: u64 = i - i % g;
            const gs: u64 = @min(g, n - g0);
            qa[j] = p[i];
            qb[j] = p[g0 + (x >> 40) % gs];
        } else {
            pair_at(7, j, n, &qa[j], &qb[j]);
        }
    }
    var acc: u64 = 0;
    const t0 = now_ns();
    for (0..passes) |_| {
        for (0..n) |j| {
            acc +%= if (uf.connected(qa[j], qb[j])) tag(j) else 0;
        }
    }
    const ns = now_ns() - t0;
    acc +%= uf.sets();
    return .{ .ops = passes * n, .ns = ns, .checksum = acc, .verify = verify_full(name, n, &uf) };
}

// set_size: passes over n setSize() queries of random elements, on a forest
// made (untimed) by n / 2 random unions, which leaves sets of very different
// sizes.
fn case_set_size(name: []const u8, n: u64) Result {
    const passes: u64 = 10;
    const q = newSlice(u32, n);
    defer alloc.free(q);
    var uf = newUF(@intCast(n));
    defer uf.deinit();
    for (0..n / 2) |j| {
        var a: u32 = 0;
        var b: u32 = 0;
        pair_at(8, j, n, &a, &b);
        _ = uf.unite(a, b);
    }
    for (0..n) |j| q[j] = @intCast(rnd(9, j) % n);
    var acc: u64 = 0;
    const t0 = now_ns();
    for (0..passes) |_| {
        for (0..n) |j| {
            acc +%= uf.setSize(q[j]) ^ (j & 1023);
        }
    }
    const ns = now_ns() - t0;
    acc +%= uf.sets();
    return .{ .ops = passes * n, .ns = ns, .checksum = acc, .verify = verify_full(name, n, &uf) };
}

const OP_UNION: u8 = 0;
const OP_CONNECTED: u8 = 1;
const OP_SET_SIZE: u8 = 2;

// percolation: rounds of site percolation on a w x w grid, w = floor(sqrt(n
// / 2)), plus a virtual top and bottom element (w * w + 2 elements). The
// cells are opened in random order; opening a cell unites it with each open
// neighbour (and with top or bottom in the first and last row), and after
// every w openings connected(top, bottom) asks whether the grid percolates.
// The stream of operations is precomputed.
fn case_percolation(name: []const u8, n: u64) Result {
    const rounds: u64 = 6;
    var w: u64 = 1;
    while ((w + 1) * (w + 1) <= n / 2) w += 1;
    const cells: u64 = w * w;
    const top: u32 = @intCast(cells);
    const bottom: u32 = @intCast(cells + 1);
    const order = newSlice(u32, cells);
    defer alloc.free(order);
    permutation(order, cells, 10);
    const open = newSlice(u8, cells);
    defer alloc.free(open);
    @memset(open, 0);
    // Capacity 2 * cells + 2 * w, as reserved by the C++ driver; the stream
    // never grows beyond it (at most 2 unions per cell, one per edge, plus
    // top/bottom unions and w queries).
    const capacity: u64 = 2 * cells + 2 * w;
    const op = newSlice(u8, capacity);
    defer alloc.free(op);
    const a = newSlice(u32, capacity);
    defer alloc.free(a);
    const b = newSlice(u32, capacity);
    defer alloc.free(b);
    var len: u64 = 0;
    for (0..cells) |k| {
        const c: u64 = order[k];
        const row = c / w;
        const col = c % w;
        open[c] = 1;
        const nb = [4]u64{ c -% w, c +% w, c -% 1, c +% 1 };
        const ok = [4]bool{ row > 0, row + 1 < w, col > 0, col + 1 < w };
        if (row == 0) {
            op[len] = OP_UNION;
            a[len] = @intCast(c);
            b[len] = top;
            len += 1;
        }
        if (row + 1 == w) {
            op[len] = OP_UNION;
            a[len] = @intCast(c);
            b[len] = bottom;
            len += 1;
        }
        for (0..4) |e| {
            if (ok[e] and open[nb[e]] != 0) {
                op[len] = OP_UNION;
                a[len] = @intCast(c);
                b[len] = @intCast(nb[e]);
                len += 1;
            }
        }
        if ((k + 1) % w == 0) {
            op[len] = OP_CONNECTED;
            a[len] = top;
            b[len] = bottom;
            len += 1;
        }
    }
    var acc: u64 = 0;
    var ns: u64 = 0;
    var h: u64 = FOLD_INIT;
    for (0..rounds) |round| {
        var uf = newUF(@intCast(cells + 2));
        defer uf.deinit();
        const t0 = now_ns();
        for (0..len) |j| {
            const yes = if (op[j] == OP_UNION) uf.unite(a[j], b[j]) else uf.connected(a[j], b[j]);
            acc +%= if (yes) tag(j) else 0;
        }
        ns += now_ns() - t0;
        acc +%= uf.sets();
        if (round + 1 == rounds) fold(&h, verify_full(name, n, &uf));
    }
    return .{ .ops = rounds * len, .ns = ns, .checksum = acc, .verify = h };
}

// kruskal_small: Kruskal's algorithm on many small graphs of v = min(n,
// 4096) vertices and 4v random edges each, taken in order (as if sorted by
// weight): unite() says whether an edge joins two components, that is,
// whether it belongs to the minimum spanning forest. Each graph has its own
// structure, which fits in the CPU caches. A pass processes all the graphs
// (about n edges in all) in one timed region, on structures created untimed
// just before it; there are several passes.
fn case_kruskal_small(name: []const u8, n: u64) Result {
    const passes: u64 = 20;
    const v: u64 = @min(n, 4096);
    const e: u64 = 4 * v;
    const graphs: u64 = @max(1, n / e);
    const len: u64 = graphs * e;
    const ea = newSlice(u32, len);
    defer alloc.free(ea);
    const eb = newSlice(u32, len);
    defer alloc.free(eb);
    for (0..len) |j| pair_at(12, j, v, &ea[j], &eb[j]);
    const ufs = newSlice(UnionFind, graphs);
    defer alloc.free(ufs);
    var acc: u64 = 0;
    var ns: u64 = 0;
    var h: u64 = FOLD_INIT;
    for (0..passes) |pass| {
        for (0..graphs) |gi| ufs[gi] = newUF(@intCast(v));
        const t0 = now_ns();
        for (0..graphs) |gi| {
            const uf = &ufs[gi];
            for (gi * e..(gi + 1) * e) |j| {
                acc +%= if (uf.unite(ea[j], eb[j])) tag(j) else 0;
            }
        }
        ns += now_ns() - t0;
        for (0..graphs) |gi| acc +%= ufs[gi].sets();
        if (pass + 1 == passes) fold(&h, verify_full(name, n, &ufs[graphs - 1]));
        for (0..graphs) |gi| ufs[gi].deinit();
    }
    return .{ .ops = passes * len, .ns = ns, .checksum = acc, .verify = h };
}

// mixed_small: streams of 2v operations on random elements of a structure of
// v = min(n, 65536) elements, which fits in the CPU caches: 40% union, 50%
// connected, 10% set_size. Over a stream the sets grow from singletons into
// one giant set. Each stream has its own structure. A pass runs all the
// streams (about n operations in all) in one timed region, on structures
// created untimed just before it; there are several passes.
fn case_mixed_small(name: []const u8, n: u64) Result {
    const passes: u64 = 10;
    const v: u64 = @min(n, 65536);
    const e: u64 = 2 * v;
    const streams: u64 = @max(1, n / e);
    const len: u64 = streams * e;
    const op = newSlice(u8, len);
    defer alloc.free(op);
    const a = newSlice(u32, len);
    defer alloc.free(a);
    const b = newSlice(u32, len);
    defer alloc.free(b);
    for (0..len) |j| {
        const x = rnd(13, j);
        const pc = x % 100;
        a[j] = @intCast((x >> 8) % v);
        b[j] = @intCast((x >> 36) % v);
        op[j] = if (pc < 40) OP_UNION else if (pc < 90) OP_CONNECTED else OP_SET_SIZE;
    }
    const ufs = newSlice(UnionFind, streams);
    defer alloc.free(ufs);
    var acc: u64 = 0;
    var ns: u64 = 0;
    var h: u64 = FOLD_INIT;
    for (0..passes) |pass| {
        for (0..streams) |si| ufs[si] = newUF(@intCast(v));
        const t0 = now_ns();
        for (0..streams) |si| {
            const uf = &ufs[si];
            for (si * e..(si + 1) * e) |j| {
                switch (op[j]) {
                    OP_UNION => acc +%= if (uf.unite(a[j], b[j])) tag(j) else 0,
                    OP_CONNECTED => acc +%= if (uf.connected(a[j], b[j])) tag(j) else 0,
                    else => acc +%= uf.setSize(a[j]) ^ (j & 1023),
                }
            }
        }
        ns += now_ns() - t0;
        for (0..streams) |si| acc +%= ufs[si].sets();
        if (pass + 1 == passes) fold(&h, verify_full(name, n, &ufs[streams - 1]));
        for (0..streams) |si| ufs[si].deinit();
    }
    return .{ .ops = passes * len, .ns = ns, .checksum = acc, .verify = h };
}

// ------------------------------------------------------------------- main

const CASES = [_][]const u8{
    "random_unions",    "chain",    "pairwise",    "find_deep",     "connected_same",
    "connected_random", "set_size", "percolation", "kruskal_small", "mixed_small",
};

fn run_case(name: []const u8, n: u64) Result {
    const eq = std.mem.eql;
    if (eq(u8, name, "random_unions")) return case_random_unions(name, n);
    if (eq(u8, name, "chain")) return case_chain(name, n);
    if (eq(u8, name, "pairwise")) return case_pairwise(name, n);
    if (eq(u8, name, "find_deep")) return case_find_deep(name, n);
    if (eq(u8, name, "connected_same")) return case_connected(name, n, true);
    if (eq(u8, name, "connected_random")) return case_connected(name, n, false);
    if (eq(u8, name, "set_size")) return case_set_size(name, n);
    if (eq(u8, name, "percolation")) return case_percolation(name, n);
    if (eq(u8, name, "kruskal_small")) return case_kruskal_small(name, n);
    if (eq(u8, name, "mixed_small")) return case_mixed_small(name, n);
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
