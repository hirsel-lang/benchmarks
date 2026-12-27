// Radix tree benchmark driver (Zig). This is a line-for-line port of the
// canonical driver, lang/cpp/driver.cpp, and must produce identical
// "checksum" and "verify" values for a correct radix tree. Targets Zig
// 0.17.0 (uses the `std.process.Init` main signature and the `std.Io`
// interface for the clock and stdout/stderr).
//
// usage: driver <case|all> <n> <reps> <warmup>
//
// For each repetition of each case, prints one JSON line:
//   {"case":"get_hit","n":1000,"rep":0,"warmup":true,"ops":1000,
//    "ns":12345,"checksum":"...","verify":"..."}
//
// Each repetition has three parts:
//   setup   (untimed)  build the workload keys and arrays and, if needed,
//                      the tree
//   timed   (timed)    a tight loop of tree operations; results are combined
//                      into "checksum" (wrapping u64 arithmetic). A few cases
//                      run it in several rounds and add the times up; the
//                      work between rounds is untimed
//   verify  (untimed)  inspect the tree; results are hashed into "verify"
//
// The timed loops only read precomputed arrays and combine what the tree
// returns; they never compute a workload value from a returned value.
//
// Keys are byte strings. All the keys of a workload live in one contiguous
// byte buffer with an array of offsets (struct KeyList), built in setup; the
// tree receives each key as a view ([]const u8) into that buffer and must
// copy whatever it keeps.

const std = @import("std");
const radix_mod = @import("radix.zig");
const RadixTree = radix_mod.RadixTree;
const Match = radix_mod.Match;

const Io = std.Io;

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

inline fn b2u(b: bool) u64 {
    return if (b) 1 else 0;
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

// The value first stored for workload key i (any i64, also negative).
inline fn val_at(i: u64) i64 {
    return asI(mix64(i ^ 0x5DEECE66D));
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

// A growable byte string (std::vector<u8> in the C++ driver).
const Bytes = std.ArrayList(u8);

fn push(out: *Bytes, b: u8) void {
    out.append(alloc, b) catch oom();
}

fn append_bytes(out: *Bytes, s: []const u8) void {
    out.appendSlice(alloc, s) catch oom();
}

// ------------------------------------------------------------ workload keys
//
// Workload key i (any u64 i) is a path of '/'-separated segments with an
// optional decimal tail, built from the digits of i:
//
//   d0 = i % 16, r = i / 16       d0 picks the first segment
//   m  = d0 % 4                   number of further segments (0 to 3)
//   bin = d0 == 3 || d0 == 14     binary keys (2 of the 16 groups)
//   key = SEG[bin][0][d0]
//   for level = 1 .. m:  key += '/' + SEG[bin][level][r % 32];  r /= 32
//   if r > 0:            key += '/' + decimal(r)
//
// decimal(r) is r in ASCII decimal digits, most significant first, with no
// leading zeros. SEG[bin][level][d] (level 0: d < 16; levels 1-3: d < 32) is
// a segment of 2 to 8 bytes made by make_segments() below: its first two
// "letters" are d >> 3 and d & 7, the rest are pseudo-random letters 0..25;
// text segments write letter x as the byte 'a' + x, binary segments as x / 2
// for even x and 255 - x / 2 for odd x (bytes 0x00-0x0C and 0xF3-0xFF).
//
// So keys share long prefixes at several depths (the same 16 first segments,
// the same 32 segments at each further level), vary from 2 to about 40
// bytes, and many are proper prefixes of others: the key with r == 0 ends
// where the keys of the same path with a tail begin, and the tail "/12" is a
// prefix of "/123". One key in eight is binary and starts with 0x00 or 0xFF.
//
// Distinct i give distinct keys: segments contain neither '/' nor digits,
// the two letters at the start of a segment identify its d, d0 fixes m and
// bin, and the tail (if any) gives r.
//
// No workload key contains '.', '~' or '!', and no tail is "0"; the driver
// uses this to make keys that are certainly absent.

const Seg = struct {
    b: [8]u8 = undefined,
    len: usize = 0,
    fn bytes(self: *const Seg) []const u8 {
        return self.b[0..self.len];
    }
};

var SEG: [2][4][32]Seg = undefined;

fn make_segments() void {
    for (0..2) |bin| {
        for (0..4) |level| {
            const count: u64 = if (level == 0) 16 else 32;
            for (0..count) |d| {
                const r = rnd(100 + @as(u64, level), d);
                const len = 2 + r % 7;
                const s = &SEG[bin][level][d];
                s.len = 0;
                for (0..len) |k| {
                    const x: u64 = if (k == 0) d >> 3 else if (k == 1) d & 7 else (r >> @intCast(5 * k + 3)) % 26;
                    var b: u8 = undefined;
                    if (bin == 1) {
                        b = @intCast(if (x % 2 == 0) x / 2 else 255 - x / 2);
                    } else {
                        b = @intCast('a' + x);
                    }
                    s.b[s.len] = b;
                    s.len += 1;
                }
            }
        }
    }
}

// Append v in decimal (no leading zeros; "0" for 0).
fn append_decimal(out: *Bytes, v0: u64) void {
    var v = v0;
    var digits: [20]u8 = undefined;
    var c: usize = 0;
    while (true) {
        digits[c] = @intCast('0' + v % 10);
        c += 1;
        v /= 10;
        if (!(v > 0)) break;
    }
    while (c > 0) {
        c -= 1;
        push(out, digits[c]);
    }
}

// Append workload key i.
fn append_key(out: *Bytes, i: u64) void {
    const d0 = i % 16;
    var r = i / 16;
    const m = d0 % 4;
    const bin: usize = if (d0 == 3 or d0 == 14) 1 else 0;
    append_bytes(out, SEG[bin][0][d0].bytes());
    var level: usize = 1;
    while (level <= m) : (level += 1) {
        push(out, '/');
        append_bytes(out, SEG[bin][level][r % 32].bytes());
        r /= 32;
    }
    if (r > 0) {
        push(out, '/');
        append_decimal(out, r);
    }
}

// Many keys in one contiguous buffer: key j is bytes[off[j] .. off[j + 1]).
// Append a key's bytes to `bytes`, then call close().
const KeyList = struct {
    bytes: Bytes = .empty,
    off: std.ArrayList(u64) = .empty,

    fn init() KeyList {
        var kl: KeyList = .{};
        kl.off.append(alloc, 0) catch oom();
        return kl;
    }
    fn deinit(self: *KeyList) void {
        self.bytes.deinit(alloc);
        self.off.deinit(alloc);
    }
    fn close(self: *KeyList) void {
        self.off.append(alloc, self.bytes.items.len) catch oom();
    }
    fn count(self: *const KeyList) u64 {
        return self.off.items.len - 1;
    }
    fn back(self: *const KeyList) u64 {
        return self.off.items[self.off.items.len - 1];
    }
    // Of the key being built.
    fn last_len(self: *const KeyList) u64 {
        return self.bytes.items.len - self.back();
    }
    inline fn at(self: *const KeyList, j: u64) []const u8 {
        return self.bytes.items[self.off.items[j]..self.off.items[j + 1]];
    }
};

// Workload keys 0 .. count-1.
fn workload_keys(count: u64) KeyList {
    var kl = KeyList.init();
    for (0..count) |i| {
        append_key(&kl.bytes, i);
        kl.close();
    }
    return kl;
}

// Insert keys[i] with val_at(i) for every i, in index order (untimed setup).
fn fill(t: *RadixTree, keys: *const KeyList) void {
    for (0..keys.count()) |i| {
        _ = t.insert(keys.at(i), val_at(i)) catch oom();
    }
}

// A pseudo-random permutation of 0 .. n-1 (Fisher-Yates driven by `salt`).
fn permutation(n: u64, salt: u64) []u64 {
    const p = newSlice(u64, n);
    for (0..n) |i| p[i] = i;
    var i: u64 = n;
    while (i > 1) : (i -= 1) {
        const j = rnd(salt, i) % i;
        std.mem.swap(u64, &p[i - 1], &p[j]);
    }
    return p;
}

// --------------------------------------------------------------- checking

// node_count() and height() must be possible for a compressed trie of len
// keys: it has the root plus at most 2 * len - 1 further nodes, at least one
// node per key, and every edge consumes at least one byte of a key of at
// most 255 bytes, and at least one key below each step.
fn check_shape(case_name: []const u8, n: u64, len: u64, nodes: u64, height: u64) void {
    const lo: u64 = @max(1, len);
    const hi: u64 = @max(1, 2 * len);
    if (nodes < lo or nodes > hi) {
        fail(case_name, n, "node_count() = {d} is impossible for a compressed trie of {d} keys (it must lie between {d} and {d})", .{ nodes, len, lo, hi });
    }
    if (height > len or height > 255) {
        fail(case_name, n, "height() = {d} is impossible for a compressed trie of {d} keys of at most 255 bytes", .{ height, len });
    }
}

fn expect(case_name: []const u8, n: u64, ok: bool, comptime what: []const u8, args: anytype) void {
    if (!ok) fail(case_name, n, "small tree: " ++ what, args);
}

fn expect_shape(case_name: []const u8, n: u64, s: *RadixTree, len: u64, nodes: u64, height: u64, after: []const u8) void {
    expect(case_name, n, s.len() == len, "len() = {d}, expected {d} after {s}", .{ s.len(), len, after });
    expect(case_name, n, s.nodeCount() == nodes, "node_count() = {d}, expected {d} after {s}", .{ s.nodeCount(), nodes, after });
    expect(case_name, n, s.height() == height, "height() = {d}, expected {d} after {s}", .{ s.height(), height, after });
}

const WORDS = [7][]const u8{ "romane", "romanus", "romulus", "rubens", "ruber", "rubicon", "rubicundus" };

// A small tree with known shape, built and taken apart again: checks
// nodeCount() and height() exactly against the definition in the
// specification, including the splits and merges.
fn check_small_tree(case_name: []const u8, n: u64) u64 {
    var h: u64 = FOLD_INIT;
    var s = RadixTree.init(alloc);
    defer s.deinit();
    const e: []const u8 = "";
    var out: [16]i64 = undefined;
    expect_shape(case_name, n, &s, 0, 1, 0, "new()");
    expect(case_name, n, s.get(e) == null, "get(\"\") on an empty tree found a value", .{});
    expect(case_name, n, s.prefixCount(e) == 0, "prefix_count(\"\") on an empty tree", .{});
    expect(case_name, n, s.prefixValues(e, out[0..16]) == 0, "prefix_values(\"\") on an empty tree", .{});
    expect(case_name, n, s.longestPrefix("rom") == null, "longest_prefix on an empty tree found a key", .{});
    expect(case_name, n, !(s.remove("rom") catch oom()), "remove on an empty tree", .{});

    for (0..7) |j| {
        expect(case_name, n, s.insert(WORDS[j], @as(i64, @intCast(j)) + 1) catch oom(), "insert(\"{s}\") of a new key returned false", .{WORDS[j]});
    }
    // root, r, rom, roman, romane, romanus, romulus, rub, rube, rubens,
    // ruber, rubic, rubicon, rubicundus
    expect_shape(case_name, n, &s, 7, 14, 4, "inserting romane romanus romulus rubens ruber rubicon rubicundus");
    _ = s.insert("rom", 10) catch oom(); // a key at an existing branching node
    expect_shape(case_name, n, &s, 8, 14, 4, "inserting rom");
    _ = s.insert("ro", 11) catch oom(); // splits the edge r -> rom
    expect_shape(case_name, n, &s, 9, 15, 5, "inserting ro");
    expect(case_name, n, !(s.insert("ro", 12) catch oom()), "insert(\"ro\") of a present key returned true", .{});

    var mt: ?Match = s.longestPrefix("romanesque");
    expect(case_name, n, mt != null and mt.?.length == 6 and mt.?.value == 1, "longest_prefix(\"romanesque\") should be romane (length 6, value 1)", .{});
    mt = s.longestPrefix("romb");
    expect(case_name, n, mt != null and mt.?.length == 3 and mt.?.value == 10, "longest_prefix(\"romb\") should be rom (length 3, value 10)", .{});
    mt = s.longestPrefix("r");
    expect(case_name, n, mt == null, "longest_prefix(\"r\") should be absent", .{});
    expect(case_name, n, s.prefixCount("rom") == 4, "prefix_count(\"rom\") != 4", .{});
    expect(case_name, n, s.prefixCount("ru") == 4, "prefix_count(\"ru\") != 4", .{});
    expect(case_name, n, s.prefixCount("rubi") == 2, "prefix_count(\"rubi\") != 2", .{});
    expect(case_name, n, s.prefixCount("romanes") == 0, "prefix_count(\"romanes\") != 0", .{});
    expect(case_name, n, s.prefixCount(e) == 9, "prefix_count(\"\") != 9", .{});
    var c: u64 = s.prefixValues("r", out[0..16]);
    expect(case_name, n, c == 9, "prefix_values(\"r\", limit 16) did not return 9 values", .{});
    // ro rom romane romanus romulus rubens ruber rubicon rubicundus
    const order = [9]i64{ 12, 10, 1, 2, 3, 4, 5, 6, 7 };
    for (0..9) |x| {
        expect(case_name, n, out[x] == order[x], "prefix_values(\"r\") did not return the values in key order", .{});
    }
    c = s.prefixValues("rub", out[0..3]);
    expect(case_name, n, c == 3 and out[0] == 4 and out[1] == 5 and out[2] == 6, "prefix_values(\"rub\", limit 3) should be the values of rubens ruber rubicon", .{});
    expect(case_name, n, s.prefixValues("rub", out[0..0]) == 0, "prefix_values with limit 0 returned values", .{});

    expect(case_name, n, s.remove("romulus") catch oom(), "remove(\"romulus\") returned false", .{});
    expect_shape(case_name, n, &s, 8, 14, 5, "removing romulus");
    _ = s.remove("rom") catch oom(); // rom is left with one child: merged
    expect_shape(case_name, n, &s, 7, 13, 4, "removing rom");
    _ = s.remove("ro") catch oom(); // ro is left with one child: merged
    expect_shape(case_name, n, &s, 6, 12, 4, "removing ro");
    _ = s.remove("ruber") catch oom();
    expect_shape(case_name, n, &s, 5, 10, 4, "removing ruber");
    _ = s.remove("romane") catch oom();
    expect_shape(case_name, n, &s, 4, 8, 4, "removing romane");
    _ = s.remove("romanus") catch oom(); // r is left with one child: merged
    expect_shape(case_name, n, &s, 3, 6, 3, "removing romanus");
    expect(case_name, n, !(s.remove("romanus") catch oom()), "remove(\"romanus\") of an absent key returned true", .{});
    expect(case_name, n, !(s.remove("rub") catch oom()), "remove(\"rub\") of a key that is only a branching point returned true", .{});
    _ = s.remove("rubens") catch oom();
    expect_shape(case_name, n, &s, 2, 4, 2, "removing rubens");
    _ = s.remove("rubicon") catch oom();
    expect_shape(case_name, n, &s, 1, 2, 1, "removing rubicon");
    mt = s.longestPrefix("rubicundusx");
    expect(case_name, n, mt != null and mt.?.length == 10 and mt.?.value == 7, "longest_prefix(\"rubicundusx\") should be rubicundus (length 10, value 7)", .{});
    _ = s.remove("rubicundus") catch oom();
    expect_shape(case_name, n, &s, 0, 1, 0, "removing every key");

    // The empty key lives at the root.
    expect(case_name, n, s.insert(e, I64_MIN) catch oom(), "insert(\"\") of a new key returned false", .{});
    expect_shape(case_name, n, &s, 1, 1, 0, "inserting the empty key into an empty tree");
    _ = s.insert("a", I64_MAX) catch oom();
    expect_shape(case_name, n, &s, 2, 2, 1, "inserting \"\" and \"a\"");
    mt = s.longestPrefix("b");
    expect(case_name, n, mt != null and mt.?.length == 0 and mt.?.value == I64_MIN, "longest_prefix(\"b\") should be the empty key", .{});
    _ = s.remove(e) catch oom();
    expect_shape(case_name, n, &s, 1, 2, 1, "removing the empty key from {\"\", \"a\"}");
    const v = s.get("a");
    expect(case_name, n, v != null and v.? == I64_MAX, "get(\"a\") lost its value", .{});
    fold(&h, s.len());
    return h;
}

// Keys inserted during verification. None of them is a workload key.
const SpecialKeys = struct {
    z1: [1]u8 = .{0x00},
    f1: [1]u8 = .{0xFF},
    z64: [64]u8 = @splat(0x00),
    z255: [255]u8 = @splat(0x00),
    f255: [255]u8 = @splat(0xFF),
    alt: [32]u8 = undefined,
    ext: Bytes = .empty, // a workload key extended by a 0x00 byte
    one: Bytes = .empty, // the first byte of a workload key alone

    fn init(self: *SpecialKeys) void {
        for (0..32) |x| self.alt[x] = if (x % 2 == 0) 0x00 else 0xFF;
        append_key(&self.ext, 0);
        push(&self.ext, 0x00);
        append_key(&self.one, 0);
        self.one.shrinkRetainingCapacity(1);
    }
    fn deinit(self: *SpecialKeys) void {
        self.ext.deinit(alloc);
        self.one.deinit(alloc);
    }
    fn list(self: *const SpecialKeys) [8][]const u8 {
        return .{ &self.z1, &self.f1, &self.z64, &self.z255, &self.f255, &self.alt, self.ext.items, self.one.items };
    }
};

const SPECIAL_VALS = [8]i64{ I64_MIN, I64_MAX, -1, 0, 1, I64_MIN + 1, 42, -42 };

fn fold_match(h: *u64, mt: ?Match) void {
    fold(h, if (mt != null) 1 else 0);
    fold(h, if (mt) |m| @as(u64, m.length) else 0);
    fold(h, if (mt) |m| asU(m.value) else 0);
}

// Hash the observable state of the tree: its length and shape, every value
// in key order, point lookups and prefix queries; then insert and remove
// special keys (the empty key, long runs of 0x00 and 0xFF bytes, extreme
// values) and check that the shape returns to what it was; check that the
// tree copies its keys; and check a small tree of known shape. The tree is
// left with the keys it had.
fn verify_full(case_name: []const u8, n: u64, t: *RadixTree) u64 {
    var h: u64 = FOLD_INIT;
    const len: u64 = t.len();
    fold(&h, len);
    const nodes0: u64 = t.nodeCount();
    const height0: u64 = t.height();
    check_shape(case_name, n, len, nodes0, height0);
    fold(&h, nodes0);
    fold(&h, height0);

    // Every value, in key order.
    const e: []const u8 = "";
    const all = newSlice(i64, len + 1);
    defer alloc.free(all);
    var c: u64 = t.prefixValues(e, all);
    if (c != len) {
        fail(case_name, n, "prefix_values(\"\") returned {d} values but len() = {d}", .{ c, len });
    }
    for (0..c) |x| fold(&h, asU(all[x]));
    const pc: u64 = t.prefixCount(e);
    if (pc != len) {
        fail(case_name, n, "prefix_count(\"\") = {d} but len() = {d}", .{ pc, len });
    }

    // Point lookups and prefix queries around workload keys.
    const out = newSlice(i64, 4097);
    defer alloc.free(out);
    var k: Bytes = .empty;
    defer k.deinit(alloc);
    var q: Bytes = .empty;
    defer q.deinit(alloc);
    for (0..64) |j| {
        k.clearRetainingCapacity();
        append_key(&k, rnd(101, j) % (2 * n));
        const v = t.get(k.items);
        fold(&h, if (v != null) 1 else 0);
        fold(&h, if (v) |x| asU(x) else 0);

        q.clearRetainingCapacity();
        append_bytes(&q, k.items);
        push(&q, '/');
        append_decimal(&q, rnd(102, j) % 1000);
        fold_match(&h, t.longestPrefix(q.items));

        const p = k.items[0 .. rnd(103, j) % (k.items.len + 1)];
        const cnt: u64 = t.prefixCount(p);
        fold(&h, cnt);
        var got: u64 = t.prefixValues(p, out[0..16]);
        if (got != @min(cnt, 16)) {
            fail(case_name, n, "prefix_values with limit 16 returned {d} values for a prefix with prefix_count() = {d}", .{ got, cnt });
        }
        for (0..got) |x| fold(&h, asU(out[x]));
        if (cnt < 4096) {
            got = t.prefixValues(p, out[0..4097]);
            if (got != cnt) {
                fail(case_name, n, "prefix_values returned {d} values for a prefix with prefix_count() = {d}", .{ got, cnt });
            }
            for (0..got) |x| fold(&h, asU(out[x]));
        }
    }

    // The empty key.
    var v: ?i64 = t.get(e);
    fold(&h, if (v != null) 1 else 0);
    fold(&h, b2u(t.insert(e, I64_MIN) catch oom()));
    fold(&h, b2u(t.insert(e, I64_MAX) catch oom())); // replaces the value
    v = t.get(e);
    fold(&h, if (v) |x| asU(x) else 0);
    var probe: Bytes = .empty;
    defer probe.deinit(alloc);
    append_key(&probe, n);
    push(&probe, '~');
    fold_match(&h, t.longestPrefix(probe.items)); // at least the empty key
    fold_match(&h, t.longestPrefix(e));
    fold(&h, t.prefixCount(e));
    fold(&h, t.len());
    fold(&h, b2u(t.remove(e) catch oom()));
    fold(&h, b2u(t.remove(e) catch oom())); // already removed
    v = t.get(e);
    fold(&h, if (v != null) 1 else 0);

    // Special keys: runs of 0x00 and 0xFF up to the longest key, keys that
    // are prefixes of each other, a key that extends a workload key and a
    // one-byte key that splits an edge near the root.
    var sks: SpecialKeys = .{};
    sks.init();
    defer sks.deinit();
    const sk = sks.list();
    for (0..sk.len) |j| fold(&h, b2u(t.insert(sk[j], SPECIAL_VALS[j]) catch oom()));
    const len1: u64 = t.len();
    const nodes1: u64 = t.nodeCount();
    const height1: u64 = t.height();
    check_shape(case_name, n, len1, nodes1, height1);
    fold(&h, len1);
    fold(&h, nodes1);
    fold(&h, height1);
    for (0..sk.len) |j| {
        v = t.get(sk[j]);
        fold(&h, if (v != null) 1 else 0);
        fold(&h, if (v) |x| asU(x) else 0);
    }
    const z256: [256]u8 = @splat(0x00);
    const f256: [256]u8 = @splat(0xFF);
    fold_match(&h, t.longestPrefix(z256[0..255]));
    fold_match(&h, t.longestPrefix(z256[0..200]));
    fold_match(&h, t.longestPrefix(f256[0..254]));
    const zf = [2]u8{ 0x00, 0x01 };
    fold_match(&h, t.longestPrefix(&zf));
    const z = z256[0..1];
    const f = f256[0..1];
    fold(&h, t.prefixCount(z));
    fold(&h, t.prefixCount(f));
    fold(&h, t.prefixCount(z256[0..64]));
    fold(&h, t.prefixCount(z256[0..65]));
    c = t.prefixValues(z, out[0..8]);
    fold(&h, c);
    for (0..c) |x| fold(&h, asU(out[x]));
    c = t.prefixValues(f, out[0..8]);
    fold(&h, c);
    for (0..c) |x| fold(&h, asU(out[x]));
    for (0..sk.len) |j| fold(&h, b2u(t.insert(sk[j], @intCast(j)) catch oom()));
    for (0..sk.len) |j| fold(&h, b2u(t.remove(sk[j]) catch oom()));
    for (0..sk.len) |j| fold(&h, b2u(t.remove(sk[j]) catch oom()));
    const len2: u64 = t.len();
    const nodes2: u64 = t.nodeCount();
    const height2: u64 = t.height();
    if (len2 != len or nodes2 != nodes0 or height2 != height0) {
        fail(case_name, n, "after inserting and removing again some keys, len() = {d}, node_count() = {d}, height() = {d}, " ++
            "but they were {d}, {d}, {d} before (removal must merge nodes back)", .{ len2, nodes2, height2, len, nodes0, height0 });
    }

    // The tree must copy the keys it keeps: the caller's buffer is reused.
    var buf: Bytes = .empty;
    defer buf.deinit(alloc);
    append_key(&buf, 1);
    push(&buf, '!');
    var same: Bytes = .empty;
    defer same.deinit(alloc);
    append_bytes(&same, buf.items);
    fold(&h, b2u(t.insert(buf.items, 77) catch oom()));
    @memset(buf.items, 'x');
    v = t.get(same.items);
    if (v == null or v.? != 77) fail(case_name, n, "the tree does not keep its own copy of a key", .{});
    fold(&h, b2u(t.remove(same.items) catch oom()));

    fold(&h, check_small_tree(case_name, n));
    return h;
}

const Result = struct {
    ops: u64,
    ns: u64,
    checksum: u64,
    verify: u64,
};

// ------------------------------------------------------------------ cases

// insert: n inserts of the workload keys in random order into an empty tree,
// which splits edges as it grows.
fn case_insert(name: []const u8, n: u64) Result {
    var keys = workload_keys(n);
    defer keys.deinit();
    const order = permutation(n, 1);
    defer alloc.free(order);
    const vals = newSlice(i64, n);
    defer alloc.free(vals);
    for (0..n) |j| vals[j] = val_at(order[j]);
    var t = RadixTree.init(alloc);
    defer t.deinit();
    var acc: u64 = 0;
    const t0 = now_ns();
    for (0..n) |j| {
        acc +%= b2u(t.insert(keys.at(order[j]), vals[j]) catch oom());
    }
    const ns = now_ns() - t0;
    return .{ .ops = n, .ns = ns, .checksum = acc, .verify = verify_full(name, n, &t) };
}

// get_hit: n lookups of present keys, in random order.
fn case_get_hit(name: []const u8, n: u64) Result {
    var keys = workload_keys(n);
    defer keys.deinit();
    var t = RadixTree.init(alloc);
    defer t.deinit();
    fill(&t, &keys);
    const q = newSlice(u64, n);
    defer alloc.free(q);
    for (0..n) |j| q[j] = rnd(3, j) % n;
    var acc: u64 = 0;
    const t0 = now_ns();
    for (0..n) |j| {
        if (t.get(keys.at(q[j]))) |v| acc +%= asU(v) +% 1;
    }
    const ns = now_ns() - t0;
    return .{ .ops = n, .ns = ns, .checksum = acc, .verify = verify_full(name, n, &t) };
}

// get_miss: n lookups of absent keys that share long prefixes with present
// ones, on a tree of n keys. For query j, with r = rnd(4, j) and i = r % n:
//   (r >> 32) % 3 == 0: key i followed by "/0" (extends a present key)
//   (r >> 32) % 3 == 1: key i with its last byte replaced by '.'
//   (r >> 32) % 3 == 2: key n + i (the same path as key i, another tail)
fn case_get_miss(name: []const u8, n: u64) Result {
    var keys = workload_keys(n);
    defer keys.deinit();
    var t = RadixTree.init(alloc);
    defer t.deinit();
    fill(&t, &keys);
    var q = KeyList.init();
    defer q.deinit();
    for (0..n) |j| {
        const r = rnd(4, j);
        const i = r % n;
        const kind = (r >> 32) % 3;
        if (kind == 0) {
            append_key(&q.bytes, i);
            push(&q.bytes, '/');
            push(&q.bytes, '0');
        } else if (kind == 1) {
            append_key(&q.bytes, i);
            q.bytes.items[q.bytes.items.len - 1] = '.';
        } else {
            append_key(&q.bytes, n + i);
        }
        q.close();
    }
    var acc: u64 = 0;
    const t0 = now_ns();
    for (0..n) |j| {
        if (t.get(q.at(j))) |v| acc +%= asU(v) +% 1;
    }
    const ns = now_ns() - t0;
    return .{ .ops = n, .ns = ns, .checksum = acc, .verify = verify_full(name, n, &t) };
}

// longest_prefix: n longest-prefix queries on a tree of n keys.
// Query j, with r = rnd(5, j), is workload key r % (2n) (present or absent)
// followed by, depending on (r >> 40) % 4: nothing; three more digits
// (100 + (r >> 48) % 900); '/' and two digits (10 + (r >> 48) % 90); or the
// bytes 0x00 0xFF.
fn case_longest_prefix(name: []const u8, n: u64) Result {
    var keys = workload_keys(n);
    defer keys.deinit();
    var t = RadixTree.init(alloc);
    defer t.deinit();
    fill(&t, &keys);
    var q = KeyList.init();
    defer q.deinit();
    for (0..n) |j| {
        const r = rnd(5, j);
        append_key(&q.bytes, r % (2 * n));
        const ext = (r >> 40) % 4;
        if (ext == 1) {
            append_decimal(&q.bytes, 100 + (r >> 48) % 900);
        } else if (ext == 2) {
            push(&q.bytes, '/');
            append_decimal(&q.bytes, 10 + (r >> 48) % 90);
        } else if (ext == 3) {
            push(&q.bytes, 0x00);
            push(&q.bytes, 0xFF);
        }
        q.close();
    }
    var acc: u64 = 0;
    const t0 = now_ns();
    for (0..n) |j| {
        if (t.longestPrefix(q.at(j))) |m| {
            acc +%= asU(m.value) +% (@as(u64, m.length) << 40);
        }
    }
    const ns = now_ns() - t0;
    return .{ .ops = n, .ns = ns, .checksum = acc, .verify = verify_full(name, n, &t) };
}

// prefix_count: 4 passes of n counts on a tree of n keys. Prefix j, with
// r = rnd(6, j), is workload key r % n cut to (r >> 32) % (len + 1) bytes,
// so answers range from 1 key to the whole tree.
fn case_prefix_count(name: []const u8, n: u64) Result {
    const passes: u64 = 4;
    var keys = workload_keys(n);
    defer keys.deinit();
    var t = RadixTree.init(alloc);
    defer t.deinit();
    fill(&t, &keys);
    var q = KeyList.init();
    defer q.deinit();
    for (0..n) |j| {
        const r = rnd(6, j);
        append_key(&q.bytes, r % n);
        const len = q.last_len();
        q.bytes.shrinkRetainingCapacity(q.back() + (r >> 32) % (len + 1));
        q.close();
    }
    var acc: u64 = 0;
    const t0 = now_ns();
    for (0..passes) |_| {
        for (0..n) |j| {
            acc +%= t.prefixCount(q.at(j));
        }
    }
    const ns = now_ns() - t0;
    return .{ .ops = passes * n, .ns = ns, .checksum = acc, .verify = verify_full(name, n, &t) };
}

// autocomplete: 2 passes of n prefixValues queries with limit 8 on a tree of
// n keys (the first 8 completions of a typed prefix). Prefix j, with
// r = rnd(7, j), is workload key r % n cut to 1 + (r >> 32) % len bytes.
fn case_autocomplete(name: []const u8, n: u64) Result {
    const passes: u64 = 2;
    const limit: u64 = 8;
    var keys = workload_keys(n);
    defer keys.deinit();
    var t = RadixTree.init(alloc);
    defer t.deinit();
    fill(&t, &keys);
    var q = KeyList.init();
    defer q.deinit();
    for (0..n) |j| {
        const r = rnd(7, j);
        append_key(&q.bytes, r % n);
        const len = q.last_len();
        q.bytes.shrinkRetainingCapacity(q.back() + 1 + (r >> 32) % len);
        q.close();
    }
    const out = newSlice(i64, limit);
    defer alloc.free(out);
    var acc: u64 = 0;
    const t0 = now_ns();
    for (0..passes) |_| {
        for (0..n) |j| {
            const c: u64 = t.prefixValues(q.at(j), out);
            acc +%= c;
            for (0..c) |x| acc +%= asU(out[x]) ^ x;
        }
    }
    const ns = now_ns() - t0;
    return .{ .ops = passes * n, .ns = ns, .checksum = acc, .verify = verify_full(name, n, &t) };
}

// scan: 8 passes that read every value of large subtrees in key order with
// prefixValues (no limit): the whole tree (prefix ""), each of the 16
// subtrees of a first segment, and each of the 384 subtrees of a first and
// second segment. A pass makes 401 calls and reads about 2.75n values.
fn case_scan(name: []const u8, n: u64) Result {
    const passes: u64 = 8;
    var keys = workload_keys(n);
    defer keys.deinit();
    var t = RadixTree.init(alloc);
    defer t.deinit();
    fill(&t, &keys);
    var q = KeyList.init();
    defer q.deinit();
    q.close(); // the empty prefix
    for (0..16) |d0| {
        const bin: usize = if (d0 == 3 or d0 == 14) 1 else 0;
        append_bytes(&q.bytes, SEG[bin][0][d0].bytes());
        q.close();
    }
    for (0..16) |d0| {
        const bin: usize = if (d0 == 3 or d0 == 14) 1 else 0;
        if (d0 % 4 == 0) continue; // keys of this group have no second segment
        for (0..32) |d1| {
            append_bytes(&q.bytes, SEG[bin][0][d0].bytes());
            push(&q.bytes, '/');
            append_bytes(&q.bytes, SEG[bin][1][d1].bytes());
            q.close();
        }
    }
    const count = q.count();
    const out = newSlice(i64, n);
    defer alloc.free(out);
    var acc: u64 = 0;
    const t0 = now_ns();
    for (0..passes) |_| {
        for (0..count) |j| {
            const c: u64 = t.prefixValues(q.at(j), out);
            acc +%= c;
            for (0..c) |x| acc +%= asU(out[x]) ^ x;
        }
    }
    const ns = now_ns() - t0;
    return .{ .ops = passes * count, .ns = ns, .checksum = acc, .verify = verify_full(name, n, &t) };
}

// remove: n removes that take all n keys out of a tree in random order,
// merging nodes all the way back to an empty tree, which must still be
// usable.
fn case_remove(name: []const u8, n: u64) Result {
    var keys = workload_keys(n);
    defer keys.deinit();
    const order = permutation(n, 8);
    defer alloc.free(order);
    var t = RadixTree.init(alloc);
    defer t.deinit();
    fill(&t, &keys);
    var acc: u64 = 0;
    const t0 = now_ns();
    for (0..n) |j| {
        acc +%= b2u(t.remove(keys.at(order[j])) catch oom());
    }
    const ns = now_ns() - t0;

    var h = verify_full(name, n, &t);
    const again: u64 = @min(n, 100); // an emptied tree must be usable again
    for (0..again) |i| fold(&h, b2u(t.insert(keys.at(i), val_at(i)) catch oom()));
    fold(&h, verify_full(name, n, &t));
    return .{ .ops = n, .ns = ns, .checksum = acc, .verify = h };
}

const OP_GET: u8 = 0;
const OP_LONGEST: u8 = 1;
const OP_COUNT: u8 = 2;
const OP_VALUES: u8 = 3;
const OP_INSERT: u8 = 4;
const OP_REMOVE: u8 = 5;

// mixed: a read-heavy stream of n operations on a tree that starts with n
// keys, over a domain of the 2n workload keys 0 .. 2n-1, where op j has
// r = rnd(9, j), p = r % 100 and key k = (r >> 8) % (2n):
//   p < 60  get(key k)
//   p < 70  longestPrefix(key k + '/' + two digits 10 + (r >> 48) % 90)
//   p < 75  prefixCount(key k without its last byte)
//   p < 80  prefixValues(key k without its last byte, limit 4)
//   p < 90  insert(key k, value (i64)mix64(r))
//   else    remove(key k)
fn case_mixed(name: []const u8, n: u64) Result {
    const limit: u64 = 4;
    const domain: u64 = 2 * n;
    const count: u64 = n;
    var keys = workload_keys(domain);
    defer keys.deinit();
    var t = RadixTree.init(alloc);
    defer t.deinit();
    for (0..n) |i| _ = t.insert(keys.at(i), val_at(i)) catch oom();
    const op = newSlice(u8, count);
    defer alloc.free(op);
    const a = newSlice(u64, count);
    defer alloc.free(a);
    const b = newSlice(i64, count);
    defer alloc.free(b);
    var q = KeyList.init(); // the derived keys of longestPrefix, prefixCount and prefixValues
    defer q.deinit();
    for (0..count) |j| {
        const r = rnd(9, j);
        const p = r % 100;
        const k = (r >> 8) % domain;
        a[j] = k;
        b[j] = 0;
        if (p < 60) {
            op[j] = OP_GET;
        } else if (p < 80) {
            op[j] = if (p < 70) OP_LONGEST else if (p < 75) OP_COUNT else OP_VALUES;
            append_key(&q.bytes, k);
            if (p < 70) {
                push(&q.bytes, '/');
                append_decimal(&q.bytes, 10 + (r >> 48) % 90);
            } else {
                _ = q.bytes.pop();
            }
            q.close();
            a[j] = q.count() - 1; // index into q
        } else if (p < 90) {
            op[j] = OP_INSERT;
            b[j] = asI(mix64(r));
        } else {
            op[j] = OP_REMOVE;
        }
    }
    const out = newSlice(i64, limit);
    defer alloc.free(out);
    var acc: u64 = 0;
    const t0 = now_ns();
    for (0..count) |j| {
        switch (op[j]) {
            OP_GET => {
                if (t.get(keys.at(a[j]))) |v| acc +%= asU(v) +% 1;
            },
            OP_LONGEST => {
                if (t.longestPrefix(q.at(a[j]))) |m| {
                    acc +%= asU(m.value) +% (@as(u64, m.length) << 40);
                }
            },
            OP_COUNT => acc +%= t.prefixCount(q.at(a[j])),
            OP_VALUES => {
                const c: u64 = t.prefixValues(q.at(a[j]), out);
                acc +%= c;
                for (0..c) |x| acc +%= asU(out[x]) ^ x;
            },
            OP_INSERT => acc +%= b2u(t.insert(keys.at(a[j]), b[j]) catch oom()),
            else => acc +%= b2u(t.remove(keys.at(a[j])) catch oom()),
        }
    }
    const ns = now_ns() - t0;
    return .{ .ops = count, .ns = ns, .checksum = acc, .verify = verify_full(name, n, &t) };
}

// churn: 3n inserts and removes on a small tree that stays inside the CPU
// caches. The domain is the workload keys 0 .. D-1 with D = 2 * min(n, 16384);
// the tree starts with keys 0 .. D/2 - 1. Op j, with r = rnd(10, j), works on
// key (r >> 1) % D: an insert with value (i64)mix64(r) if r is odd, else a
// remove. Inserts of absent keys split edges, removes merge nodes again.
fn case_churn(name: []const u8, n: u64) Result {
    const domain: u64 = 2 * @as(u64, @min(n, 16384));
    const count: u64 = 3 * n;
    var keys = workload_keys(domain);
    defer keys.deinit();
    var t = RadixTree.init(alloc);
    defer t.deinit();
    for (0..domain / 2) |i| _ = t.insert(keys.at(i), val_at(i)) catch oom();
    const op = newSlice(u8, count);
    defer alloc.free(op);
    const a = newSlice(u64, count);
    defer alloc.free(a);
    const b = newSlice(i64, count);
    defer alloc.free(b);
    for (0..count) |j| {
        const r = rnd(10, j);
        a[j] = (r >> 1) % domain;
        if (r & 1 != 0) {
            op[j] = OP_INSERT;
            b[j] = asI(mix64(r));
        } else {
            op[j] = OP_REMOVE;
            b[j] = 0;
        }
    }
    var acc: u64 = 0;
    const t0 = now_ns();
    for (0..count) |j| {
        if (op[j] == OP_INSERT) {
            acc +%= b2u(t.insert(keys.at(a[j]), b[j]) catch oom());
        } else {
            acc +%= b2u(t.remove(keys.at(a[j])) catch oom());
        }
    }
    const ns = now_ns() - t0;
    return .{ .ops = count, .ns = ns, .checksum = acc, .verify = verify_full(name, n, &t) };
}

// ------------------------------------------------------------------- main

const CASES = [_][]const u8{
    "insert",       "get_hit", "get_miss", "longest_prefix", "prefix_count",
    "autocomplete", "scan",    "remove",   "mixed",          "churn",
};

fn run_case(name: []const u8, n: u64) Result {
    const eq = std.mem.eql;
    if (eq(u8, name, "insert")) return case_insert(name, n);
    if (eq(u8, name, "get_hit")) return case_get_hit(name, n);
    if (eq(u8, name, "get_miss")) return case_get_miss(name, n);
    if (eq(u8, name, "longest_prefix")) return case_longest_prefix(name, n);
    if (eq(u8, name, "prefix_count")) return case_prefix_count(name, n);
    if (eq(u8, name, "autocomplete")) return case_autocomplete(name, n);
    if (eq(u8, name, "scan")) return case_scan(name, n);
    if (eq(u8, name, "remove")) return case_remove(name, n);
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

    make_segments();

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
