const std = @import("std");

pub const Entry = struct { key: i64, value: i64 };

const SIGN_BIT: u64 = @as(u64, 1) << 63;
const SENTINEL: i128 = std.math.minInt(i128);
const INITIAL_CAP: usize = 64;
const PREFETCH_THRESHOLD: usize = 4096;
const CACHE_BLOCK_THRESHOLD: usize = 32768;

inline fn pack(key: i64, value: i64) i128 {
    const hi: u128 = @as(u128, @as(u64, @bitCast(key))) << 64;
    const lo: u128 = @as(u128, @as(u64, @bitCast(value)) ^ SIGN_BIT);
    return @bitCast(hi | lo);
}

inline fn unpack(item: i128) Entry {
    const bits: u128 = @bitCast(item);
    const key: i64 = @bitCast(@as(u64, @truncate(bits >> 64)));
    const value: i64 = @bitCast(@as(u64, @truncate(bits)) ^ SIGN_BIT);
    return .{ .key = key, .value = value };
}

inline fn siftUp(data: [*]i128, start: usize, item: i128) void {
    var pos = start;
    var parent_pos = pos >> 1;
    var parent = data[parent_pos];
    while (item < parent) {
        data[pos] = parent;
        pos = parent_pos;
        parent_pos = pos >> 1;
        parent = data[parent_pos];
    }
    data[pos] = item;
}

inline fn siftStep(data: [*]i128, pos: usize) usize {
    const left = pos << 1;
    const l = data[left];
    const r = data[left + 1];
    const right_smaller = r < l;
    data[pos] = if (right_smaller) r else l;
    return left + @intFromBool(right_smaller);
}

fn siftDownFloyd(data: [*]i128, n: usize, item: i128) void {
    const limit = (n - 1) >> 1;
    var pos: usize = 1;
    if (n <= PREFETCH_THRESHOLD) {
        while (pos <= limit) {
            pos = siftStep(data, pos);
        }
    } else {
        // Top 9 levels (pos 1..511) are L1-resident; no prefetching needed.
        for (0..9) |_| {
            pos = siftStep(data, pos);
        }
        // Levels 9..16: prefetch 3 levels ahead (all 8 great-grandchildren share one 128B cache line).
        const p3_mid = @min(n >> 3, 131071);
        while (pos <= p3_mid) {
            @prefetch(&data[pos << 3], .{ .rw = .read, .locality = 3, .cache = .data });
            pos = siftStep(data, pos);
        }
        // Level 17+: prefetch 3 levels ahead plus both 128B cache lines 4 levels ahead
        // so all DRAM-resident levels overlap in flight.
        const p3_end = n >> 3;
        while (pos <= p3_end) {
            @prefetch(&data[pos << 3], .{ .rw = .read, .locality = 3, .cache = .data });
            const g4 = pos << 4;
            if (g4 <= n) {
                @prefetch(&data[g4], .{ .rw = .read, .locality = 3, .cache = .data });
                if (g4 + 8 <= n) {
                    @prefetch(&data[g4 + 8], .{ .rw = .read, .locality = 3, .cache = .data });
                }
            }
            pos = siftStep(data, pos);
        }
        while (pos <= limit) {
            pos = siftStep(data, pos);
        }
    }
    const left = pos << 1;
    if (left == n) {
        data[pos] = data[left];
        pos = left;
    }
    siftUp(data, pos, item);
}

inline fn siftDownSubtreeFloyd(data: [*]i128, n: usize, limit: usize, start: usize) void {
    const x = data[start];
    var pos = start;
    while (pos <= limit) {
        pos = siftStep(data, pos);
    }
    const left = pos << 1;
    if (left == n) {
        data[pos] = data[left];
        pos = left;
    }
    while (pos > start) {
        const parent_pos = pos >> 1;
        const parent = data[parent_pos];
        if (x < parent) {
            data[pos] = parent;
            pos = parent_pos;
        } else {
            break;
        }
    }
    data[pos] = x;
}

inline fn heapifyHeight1Range(data: [*]i128, lo: usize, hi: usize) void {
    for (lo..hi) |u| {
        const c = u << 1;
        const l = data[c];
        const r = data[c + 1];
        const x = data[u];
        const right_smaller = r < l;
        const min_idx = c + @intFromBool(right_smaller);
        const min_c = if (right_smaller) r else l;
        const do_swap = min_c < x;
        data[u] = if (do_swap) min_c else x;
        data[min_idx] = if (do_swap) x else min_c;
    }
}

pub const Heap = struct {
    allocator: std.mem.Allocator,
    data: [*]i128,
    size: usize,
    cap: usize,

    pub fn init(allocator: std.mem.Allocator) Heap {
        return .{
            .allocator = allocator,
            .data = undefined,
            .size = 0,
            .cap = 0,
        };
    }

    pub fn build(allocator: std.mem.Allocator, keys: []const i64, values: []const i64) std.mem.Allocator.Error!Heap {
        const m = keys.len;
        if (m == 0) return Heap.init(allocator);

        // Allocate 1.25x + 8 headroom so subsequent pushes (e.g., mixed workload)
        // avoid immediate reallocation while untouched pages cost no physical RAM.
        const cap = m + (m >> 2) + 8;
        const buf = try allocator.alloc(i128, cap);
        const data = buf.ptr;
        data[0] = SENTINEL;

        if (m == 1) {
            data[1] = pack(keys[0], values[0]);
            return .{
                .allocator = allocator,
                .data = data,
                .size = 1,
                .cap = cap,
            };
        }

        const half = m >> 1;
        const limit = (m - 1) >> 1;
        const h2_end = m >> 2;

        if (m < CACHE_BLOCK_THRESHOLD) {
            for (keys, values, buf[1 .. m + 1]) |k, v, *dst| {
                dst.* = pack(k, v);
            }
            if ((m & 1) == 0) {
                const x = data[half];
                const l = data[m];
                const do_swap = l < x;
                data[half] = if (do_swap) l else x;
                data[m] = if (do_swap) x else l;
            }
            if (h2_end < limit) {
                heapifyHeight1Range(data, h2_end + 1, limit + 1);
            }
            var i = h2_end;
            while (i > 0) : (i -= 1) {
                siftDownSubtreeFloyd(data, m, limit, i);
            }
        } else {
            // Cache-blocked build: partition nodes >= root_start into subtrees of ~128-256 KB
            // (well inside L2 cache), pack and heapify each subtree while hot, then finish top nodes.
            const shift: std.math.Log2Int(usize) = @intCast(@bitSizeOf(usize) - @clz(m >> 14));
            const root_start: usize = @as(usize, 1) << shift;
            const root_end: usize = root_start << 1;

            for (root_start..root_end) |r| {
                var s: std.math.Log2Int(usize) = 0;
                while (true) : (s += 1) {
                    const lo = r << s;
                    if (lo > m) break;
                    const hi = @min((r + 1) << s, m + 1);
                    for (keys[lo - 1 .. hi - 1], values[lo - 1 .. hi - 1], data[lo..hi]) |k, v, *dst| {
                        dst.* = pack(k, v);
                    }
                }

                var hs: std.math.Log2Int(usize) = s - 1;
                while (true) {
                    const lo = r << hs;
                    if (lo <= half) {
                        const hi = @min((r + 1) << hs, half + 1);
                        const h2_hi = @min(hi, h2_end + 1);
                        if (lo < h2_hi) {
                            var u = h2_hi;
                            while (u > lo) {
                                u -= 1;
                                siftDownSubtreeFloyd(data, m, limit, u);
                            }
                        }
                        const h1_lo = @max(lo, h2_end + 1);
                        const h1_hi = @min(hi, limit + 1);
                        if (h1_lo < h1_hi) {
                            heapifyHeight1Range(data, h1_lo, h1_hi);
                        }
                        if ((m & 1) == 0 and half >= lo and half < hi) {
                            const x = data[half];
                            const l = data[m];
                            const do_swap = l < x;
                            data[half] = if (do_swap) l else x;
                            data[m] = if (do_swap) x else l;
                        }
                    }
                    if (hs == 0) break;
                    hs -= 1;
                }
            }

            // Pack and heapify the small top portion (1 .. root_start - 1).
            for (keys[0 .. root_start - 1], values[0 .. root_start - 1], data[1..root_start]) |k, v, *dst| {
                dst.* = pack(k, v);
            }
            var i: usize = root_start - 1;
            while (i > 0) : (i -= 1) {
                siftDownSubtreeFloyd(data, m, limit, i);
            }
        }

        return .{
            .allocator = allocator,
            .data = data,
            .size = m,
            .cap = cap,
        };
    }

    pub fn deinit(self: *Heap) void {
        if (self.cap > 0) {
            self.allocator.free(self.data[0..self.cap]);
            self.cap = 0;
            self.size = 0;
        }
    }

    noinline fn grow(self: *Heap) std.mem.Allocator.Error!void {
        if (self.cap == 0) {
            const buf = try self.allocator.alloc(i128, INITIAL_CAP);
            buf[0] = SENTINEL;
            self.data = buf.ptr;
            self.cap = INITIAL_CAP;
        } else {
            const new_cap = self.cap * 2;
            const buf = try self.allocator.realloc(self.data[0..self.cap], new_cap);
            self.data = buf.ptr;
            self.cap = new_cap;
        }
    }

    pub fn push(self: *Heap, key: i64, value: i64) std.mem.Allocator.Error!void {
        const new_size = self.size + 1;
        if (new_size >= self.cap) {
            @branchHint(.cold);
            try self.grow();
        }
        self.size = new_size;
        siftUp(self.data, new_size, pack(key, value));
    }

    pub fn peek(self: *const Heap) ?Entry {
        if (self.size == 0) return null;
        return unpack(self.data[1]);
    }

    pub fn pop(self: *Heap) ?Entry {
        const n = self.size;
        if (n == 0) return null;
        const data = self.data;
        const min_item = data[1];
        const new_size = n - 1;
        self.size = new_size;
        if (new_size > 0) {
            const last = data[n];
            siftDownFloyd(data, new_size, last);
        }
        return unpack(min_item);
    }

    pub fn replace(self: *Heap, key: i64, value: i64) std.mem.Allocator.Error!?Entry {
        const n = self.size;
        if (n == 0) {
            @branchHint(.cold);
            try self.push(key, value);
            return null;
        }
        const data = self.data;
        const min_item = data[1];
        const new_item = pack(key, value);
        if (min_item < new_item) {
            siftDownFloyd(data, n, new_item);
        } else {
            @branchHint(.unlikely);
            data[1] = new_item;
        }
        return unpack(min_item);
    }

    pub fn pushPop(self: *Heap, key: i64, value: i64) Entry {
        const n = self.size;
        if (n == 0) return .{ .key = key, .value = value };
        const data = self.data;
        const min_item = data[1];
        const new_item = pack(key, value);
        if (min_item < new_item) {
            siftDownFloyd(data, n, new_item);
            return unpack(min_item);
        }
        return .{ .key = key, .value = value };
    }

    pub fn len(self: *const Heap) usize {
        return self.size;
    }

    pub fn slot(self: *const Heap, i: usize) Entry {
        return unpack(self.data[i + 1]);
    }
};
