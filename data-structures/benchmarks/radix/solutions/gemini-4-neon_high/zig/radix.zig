const std = @import("std");

pub const Match = struct {
    length: usize,
    value: i64,
};

const NodeTag = enum(u3) {
    leaf = 0,
    n1 = 1,
    n4 = 2,
    n16 = 3,
    n48 = 4,
    n256 = 5,
    _,
};

const NodeRef = u32;
const NULL_REF: NodeRef = 0xFFFF_FFFF;
const NULL_IDX: u32 = 0xFFFF_FFFF;
const IDX_MASK: u32 = 0x1FFF_FFFF;

inline fn makeRef(tag: NodeTag, idx: u32) NodeRef {
    return (@as(u32, @intFromEnum(tag)) << 29) | idx;
}

inline fn refTag(ref: NodeRef) NodeTag {
    return @enumFromInt(@as(u3, @truncate(ref >> 29)));
}

inline fn refIdx(ref: NodeRef) u32 {
    return ref & IDX_MASK;
}

// ------------------------------------------------------------------ Node types
// Cache-line-aligned adaptive node types (Apple M3: 128B cache lines).
// Each non-root node omits the first byte of its incoming edge label because
// the parent already stores that branching byte. Thus `rest_len` is in 0..254
// and 1-byte edges have `rest_len == 0` (zero label comparison).

const Leaf = extern struct {
    const INLINE_CAP: usize = 23;
    value: i64 align(32),
    rest_len: u8,
    label_buf: [INLINE_CAP]u8,
};

const Node1 = extern struct {
    const INLINE_CAP: usize = 13;
    value: i64 align(32),
    subtree_count: u32,
    child: NodeRef,
    child_key: u8,
    has_value: u8,
    rest_len: u8,
    label_buf: [INLINE_CAP]u8,
};

const Node4 = extern struct {
    const INLINE_CAP: usize = 28;
    value: i64 align(64),
    subtree_count: u32,
    children: [4]NodeRef,
    keys: [4]u8,
    num_children: u8,
    has_value: u8,
    rest_len: u8,
    _pad: u8,
    label_buf: [INLINE_CAP]u8,

    inline fn findChild(self: *const Node4, b: u8) ?usize {
        const w = std.mem.readInt(u32, &self.keys, .little);
        const x = w ^ (@as(u32, b) *% 0x01010101);
        const z = (x -% 0x01010101) & ~x & 0x80808080;
        const shift: u5 = @intCast((4 - self.num_children) * 8);
        const hit = z & (~@as(u32, 0) >> shift);
        if (hit == 0) return null;
        return @ctz(hit) >> 3;
    }

    inline fn insertSorted(self: *Node4, b: u8, child: NodeRef) void {
        var pos: usize = self.num_children;
        while (pos > 0 and self.keys[pos - 1] > b) : (pos -= 1) {
            self.keys[pos] = self.keys[pos - 1];
            self.children[pos] = self.children[pos - 1];
        }
        self.keys[pos] = b;
        self.children[pos] = child;
        self.num_children += 1;
    }

    inline fn removeAt(self: *Node4, slot: usize) void {
        const last = self.num_children - 1;
        var i = slot;
        while (i < last) : (i += 1) {
            self.keys[i] = self.keys[i + 1];
            self.children[i] = self.children[i + 1];
        }
        self.num_children = last;
    }
};

const Node16 = extern struct {
    const INLINE_CAP: usize = 32;
    const IOTA: @Vector(16, u8) = .{ 0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15 };
    const FF16: @Vector(16, u8) = @splat(255);

    value: i64 align(128),
    subtree_count: u32,
    num_children: u8,
    has_value: u8,
    rest_len: u8,
    _pad: u8,
    keys: [16]u8,
    children: [16]NodeRef,
    label_buf: [INLINE_CAP]u8,

    // Uses portable SIMD + horizontal min (`uminv` on arm64) for ~7-cycle branchless lookup.
    inline fn findChild(self: *const Node16, b: u8) ?usize {
        const kvec: @Vector(16, u8) = self.keys;
        const eq = kvec == @as(@Vector(16, u8), @splat(b));
        const idx_vec = @select(u8, eq, IOTA, FF16);
        const min_idx = @reduce(.Min, idx_vec);
        if (min_idx < self.num_children) return min_idx;
        return null;
    }

    inline fn insertSorted(self: *Node16, b: u8, child: NodeRef) void {
        const kvec: @Vector(16, u8) = self.keys;
        const ge = kvec >= @as(@Vector(16, u8), @splat(b));
        const idx_vec = @select(u8, ge, IOTA, FF16);
        const pos: usize = @min(@as(usize, @reduce(.Min, idx_vec)), self.num_children);
        var i: usize = self.num_children;
        while (i > pos) : (i -= 1) {
            self.keys[i] = self.keys[i - 1];
            self.children[i] = self.children[i - 1];
        }
        self.keys[pos] = b;
        self.children[pos] = child;
        self.num_children += 1;
    }

    inline fn removeAt(self: *Node16, slot: usize) void {
        const last = self.num_children - 1;
        var i = slot;
        while (i < last) : (i += 1) {
            self.keys[i] = self.keys[i + 1];
            self.children[i] = self.children[i + 1];
        }
        self.num_children = last;
    }
};

const Node48 = extern struct {
    const INLINE_CAP: usize = 8;
    value: i64 align(128),
    subtree_count: u32,
    num_children: u8,
    has_value: u8,
    rest_len: u8,
    _pad: u8,
    used_slots: u64,
    bitmap: [4]u64,
    label_buf: [INLINE_CAP]u8,
    index: [256]u8,
    children: [48]NodeRef,

    inline fn addChild(self: *Node48, b: u8, child: NodeRef) void {
        const slot: u8 = @intCast(@ctz(~self.used_slots));
        self.used_slots |= (@as(u64, 1) << @as(u6, @intCast(slot)));
        self.index[b] = slot;
        self.children[slot] = child;
        setBit(&self.bitmap, b);
        self.num_children += 1;
    }

    inline fn removeChild(self: *Node48, b: u8) void {
        const slot = self.index[b];
        self.index[b] = 0xFF;
        self.used_slots &= ~(@as(u64, 1) << @as(u6, @intCast(slot)));
        clearBit(&self.bitmap, b);
        self.num_children -= 1;
    }
};

const Node256 = extern struct {
    const INLINE_CAP: usize = 16;
    value: i64 align(64),
    subtree_count: u32,
    num_children: u16,
    has_value: u8,
    rest_len: u8,
    bitmap: [4]u64,
    label_buf: [INLINE_CAP]u8,
    children: [256]NodeRef,

    inline fn addChild(self: *Node256, b: u8, child: NodeRef) void {
        self.children[b] = child;
        setBit(&self.bitmap, b);
        self.num_children += 1;
    }

    inline fn removeChild(self: *Node256, b: u8) void {
        self.children[b] = NULL_REF;
        clearBit(&self.bitmap, b);
        self.num_children -= 1;
    }
};

comptime {
    std.debug.assert(@sizeOf(Leaf) == 32);
    std.debug.assert(@sizeOf(Node1) == 32);
    std.debug.assert(@sizeOf(Node4) == 64);
    std.debug.assert(@sizeOf(Node16) == 128);
    std.debug.assert(@sizeOf(Node48) == 512);
    std.debug.assert(@sizeOf(Node256) == 1088);
}

// ------------------------------------------------------------------ Ext labels

fn ExtSlot(comptime N: usize) type {
    return extern struct {
        data: [N]u8 align(4),
    };
}

const Ext16 = ExtSlot(16);
const Ext32 = ExtSlot(32);
const Ext64 = ExtSlot(64);
const Ext128 = ExtSlot(128);
const Ext256 = ExtSlot(256);

inline fn extClass(byte_len: usize) u3 {
    if (byte_len <= 16) return 0;
    if (byte_len <= 32) return 1;
    if (byte_len <= 64) return 2;
    if (byte_len <= 128) return 3;
    return 4;
}

// ------------------------------------------------------------------ Slab Pool

fn Pool(comptime T: type, comptime init_cap: u32) type {
    comptime {
        std.debug.assert(@sizeOf(T) >= @sizeOf(u32));
        std.debug.assert(@alignOf(T) >= @alignOf(u32));
    }
    return struct {
        const Self = @This();
        items: [*]T = undefined,
        len: u32 = 0,
        cap: u32 = 0,
        free_head: u32 = NULL_IDX,

        inline fn at(self: *const Self, idx: u32) *T {
            return &self.items[idx];
        }

        inline fn allocSlot(self: *Self, allocator: std.mem.Allocator) std.mem.Allocator.Error!u32 {
            if (self.free_head != NULL_IDX) {
                const idx = self.free_head;
                const next_ptr: *const u32 = @ptrCast(&self.items[idx]);
                self.free_head = next_ptr.*;
                return idx;
            }
            if (self.len == self.cap) {
                @branchHint(.cold);
                try self.grow(allocator);
            }
            const idx = self.len;
            self.len += 1;
            return idx;
        }

        inline fn freeSlot(self: *Self, idx: u32) void {
            const next_ptr: *u32 = @ptrCast(&self.items[idx]);
            next_ptr.* = self.free_head;
            self.free_head = idx;
        }

        fn grow(self: *Self, allocator: std.mem.Allocator) std.mem.Allocator.Error!void {
            const new_cap: u32 = if (self.cap == 0)
                init_cap
            else if (self.cap > (1 << 28))
                return error.OutOfMemory
            else
                self.cap * 2;
            const new_slice = if (self.cap == 0)
                try allocator.alloc(T, new_cap)
            else
                try allocator.realloc(self.items[0..self.cap], new_cap);
            self.items = new_slice.ptr;
            self.cap = @intCast(new_slice.len);
        }

        fn deinit(self: *Self, allocator: std.mem.Allocator) void {
            if (self.cap != 0) {
                allocator.free(self.items[0..self.cap]);
                self.cap = 0;
                self.len = 0;
                self.free_head = NULL_IDX;
            }
        }
    };
}

// ------------------------------------------------------------------ Helpers

inline fn setBit(bm: *[4]u64, b: u8) void {
    bm[b >> 6] |= (@as(u64, 1) << @as(u6, @truncate(b)));
}

inline fn clearBit(bm: *[4]u64, b: u8) void {
    bm[b >> 6] &= ~(@as(u64, 1) << @as(u6, @truncate(b)));
}

// Fast exact byte equality without reading out of bounds.
inline fn eqlBytes(a: [*]const u8, b: [*]const u8, byte_len: usize) bool {
    if (byte_len <= 8) {
        if (byte_len >= 4) {
            const a0 = std.mem.readInt(u32, a[0..4], .little);
            const b0 = std.mem.readInt(u32, b[0..4], .little);
            const a1 = std.mem.readInt(u32, (a + byte_len - 4)[0..4], .little);
            const b1 = std.mem.readInt(u32, (b + byte_len - 4)[0..4], .little);
            return (a0 ^ b0) | (a1 ^ b1) == 0;
        }
        if (byte_len >= 2) {
            const a0 = std.mem.readInt(u16, a[0..2], .little);
            const b0 = std.mem.readInt(u16, b[0..2], .little);
            return a0 == b0 and a[byte_len - 1] == b[byte_len - 1];
        }
        if (byte_len == 1) return a[0] == b[0];
        return true;
    }
    if (byte_len <= 16) {
        const a0 = std.mem.readInt(u64, a[0..8], .little);
        const b0 = std.mem.readInt(u64, b[0..8], .little);
        const a1 = std.mem.readInt(u64, (a + byte_len - 8)[0..8], .little);
        const b1 = std.mem.readInt(u64, (b + byte_len - 8)[0..8], .little);
        return (a0 ^ b0) | (a1 ^ b1) == 0;
    }
    var i: usize = 0;
    while (i + 8 <= byte_len) : (i += 8) {
        const av = std.mem.readInt(u64, (a + i)[0..8], .little);
        const bv = std.mem.readInt(u64, (b + i)[0..8], .little);
        if (av != bv) return false;
    }
    const a1 = std.mem.readInt(u64, (a + byte_len - 8)[0..8], .little);
    const b1 = std.mem.readInt(u64, (b + byte_len - 8)[0..8], .little);
    return a1 == b1;
}

inline fn lcpLen(a: [*]const u8, b: [*]const u8, max_len: usize) usize {
    var i: usize = 0;
    while (i + 8 <= max_len) : (i += 8) {
        const av = std.mem.readInt(u64, (a + i)[0..8], .little);
        const bv = std.mem.readInt(u64, (b + i)[0..8], .little);
        const diff = av ^ bv;
        if (diff != 0) return i + (@ctz(diff) >> 3);
    }
    while (i < max_len) : (i += 1) {
        if (a[i] != b[i]) return i;
    }
    return max_len;
}

const RemoveStep = struct {
    ref: NodeRef,
    byte: u8,
};

// ------------------------------------------------------------------ RadixTree

pub const RadixTree = struct {
    allocator: std.mem.Allocator,
    root_children: ?*[256]NodeRef = null,
    root_bitmap: [4]u64 = .{ 0, 0, 0, 0 },
    root_value: i64 = 0,
    root_has_value: bool = false,
    total_len: usize = 0,

    leaves: Pool(Leaf, 64) = .{},
    n1s: Pool(Node1, 32) = .{},
    n4s: Pool(Node4, 32) = .{},
    n16s: Pool(Node16, 16) = .{},
    n48s: Pool(Node48, 4) = .{},
    n256s: Pool(Node256, 2) = .{},

    ext16: Pool(Ext16, 16) = .{},
    ext32: Pool(Ext32, 16) = .{},
    ext64: Pool(Ext64, 16) = .{},
    ext128: Pool(Ext128, 16) = .{},
    ext256: Pool(Ext256, 8) = .{},

    pub fn init(allocator: std.mem.Allocator) RadixTree {
        return .{ .allocator = allocator };
    }

    pub fn deinit(self: *RadixTree) void {
        if (self.root_children) |rc| {
            self.allocator.destroy(rc);
            self.root_children = null;
        }
        self.leaves.deinit(self.allocator);
        self.n1s.deinit(self.allocator);
        self.n4s.deinit(self.allocator);
        self.n16s.deinit(self.allocator);
        self.n48s.deinit(self.allocator);
        self.n256s.deinit(self.allocator);
        self.ext16.deinit(self.allocator);
        self.ext32.deinit(self.allocator);
        self.ext64.deinit(self.allocator);
        self.ext128.deinit(self.allocator);
        self.ext256.deinit(self.allocator);
    }

    // --------------------------------------------------- Ext label helpers

    inline fn extPtr(self: *const RadixTree, byte_len: usize, idx: u32) [*]const u8 {
        return switch (extClass(byte_len)) {
            0 => &self.ext16.at(idx).data,
            1 => &self.ext32.at(idx).data,
            2 => &self.ext64.at(idx).data,
            3 => &self.ext128.at(idx).data,
            else => &self.ext256.at(idx).data,
        };
    }

    fn allocExtLabel(self: *RadixTree, src: []const u8) std.mem.Allocator.Error!u32 {
        switch (extClass(src.len)) {
            0 => {
                const idx = try self.ext16.allocSlot(self.allocator);
                @memcpy(self.ext16.at(idx).data[0..src.len], src);
                return idx;
            },
            1 => {
                const idx = try self.ext32.allocSlot(self.allocator);
                @memcpy(self.ext32.at(idx).data[0..src.len], src);
                return idx;
            },
            2 => {
                const idx = try self.ext64.allocSlot(self.allocator);
                @memcpy(self.ext64.at(idx).data[0..src.len], src);
                return idx;
            },
            3 => {
                const idx = try self.ext128.allocSlot(self.allocator);
                @memcpy(self.ext128.at(idx).data[0..src.len], src);
                return idx;
            },
            else => {
                const idx = try self.ext256.allocSlot(self.allocator);
                @memcpy(self.ext256.at(idx).data[0..src.len], src);
                return idx;
            },
        }
    }

    fn freeExtLabel(self: *RadixTree, byte_len: usize, idx: u32) void {
        switch (extClass(byte_len)) {
            0 => self.ext16.freeSlot(idx),
            1 => self.ext32.freeSlot(idx),
            2 => self.ext64.freeSlot(idx),
            3 => self.ext128.freeSlot(idx),
            else => self.ext256.freeSlot(idx),
        }
    }

    inline fn nodeRestPtr(self: *const RadixTree, comptime T: type, n: *const T) [*]const u8 {
        if (n.rest_len <= T.INLINE_CAP) {
            return &n.label_buf;
        }
        const ext_idx = std.mem.readInt(u32, n.label_buf[0..4], .little);
        return self.extPtr(n.rest_len, ext_idx);
    }

    fn initNodeLabel(self: *RadixTree, comptime T: type, n: *T, src: []const u8) std.mem.Allocator.Error!void {
        n.rest_len = @intCast(src.len);
        if (src.len <= T.INLINE_CAP) {
            if (src.len != 0) @memcpy(n.label_buf[0..src.len], src);
        } else {
            const ext_idx = try self.allocExtLabel(src);
            std.mem.writeInt(u32, n.label_buf[0..4], ext_idx, .little);
        }
    }

    fn transferLabel(
        self: *RadixTree,
        comptime SrcT: type,
        src: *const SrcT,
        comptime DstT: type,
        dst: *DstT,
    ) std.mem.Allocator.Error!void {
        const rlen: usize = src.rest_len;
        dst.rest_len = src.rest_len;
        const src_is_ext = rlen > SrcT.INLINE_CAP;
        const dst_is_ext = rlen > DstT.INLINE_CAP;
        if (!src_is_ext and !dst_is_ext) {
            if (rlen != 0) @memcpy(dst.label_buf[0..rlen], src.label_buf[0..rlen]);
        } else if (src_is_ext and dst_is_ext) {
            dst.label_buf[0..4].* = src.label_buf[0..4].*;
        } else if (src_is_ext and !dst_is_ext) {
            const ext_idx = std.mem.readInt(u32, src.label_buf[0..4], .little);
            const ptr = self.extPtr(rlen, ext_idx);
            @memcpy(dst.label_buf[0..rlen], ptr[0..rlen]);
            self.freeExtLabel(rlen, ext_idx);
        } else {
            const ext_idx = try self.allocExtLabel(src.label_buf[0..rlen]);
            std.mem.writeInt(u32, dst.label_buf[0..4], ext_idx, .little);
        }
    }

    fn freeNodeExtLabel(self: *RadixTree, comptime T: type, n: *const T) void {
        if (n.rest_len > T.INLINE_CAP) {
            const ext_idx = std.mem.readInt(u32, n.label_buf[0..4], .little);
            self.freeExtLabel(n.rest_len, ext_idx);
        }
    }

    fn replaceNodeLabel(self: *RadixTree, ref: NodeRef, src: []const u8) std.mem.Allocator.Error!void {
        switch (refTag(ref)) {
            .leaf => try self.replaceNodeLabelTyped(Leaf, self.leaves.at(refIdx(ref)), src),
            .n1 => try self.replaceNodeLabelTyped(Node1, self.n1s.at(refIdx(ref)), src),
            .n4 => try self.replaceNodeLabelTyped(Node4, self.n4s.at(refIdx(ref)), src),
            .n16 => try self.replaceNodeLabelTyped(Node16, self.n16s.at(refIdx(ref)), src),
            .n48 => try self.replaceNodeLabelTyped(Node48, self.n48s.at(refIdx(ref)), src),
            .n256 => try self.replaceNodeLabelTyped(Node256, self.n256s.at(refIdx(ref)), src),
            else => unreachable,
        }
    }

    fn replaceNodeLabelTyped(self: *RadixTree, comptime T: type, n: *T, src: []const u8) std.mem.Allocator.Error!void {
        const old_len: usize = n.rest_len;
        const old_is_ext = old_len > T.INLINE_CAP;
        const new_is_ext = src.len > T.INLINE_CAP;
        if (!old_is_ext and !new_is_ext) {
            n.rest_len = @intCast(src.len);
            if (src.len != 0) @memcpy(n.label_buf[0..src.len], src);
        } else if (old_is_ext and !new_is_ext) {
            const old_idx = std.mem.readInt(u32, n.label_buf[0..4], .little);
            n.rest_len = @intCast(src.len);
            if (src.len != 0) @memcpy(n.label_buf[0..src.len], src);
            self.freeExtLabel(old_len, old_idx);
        } else if (!old_is_ext and new_is_ext) {
            const new_idx = try self.allocExtLabel(src);
            n.rest_len = @intCast(src.len);
            std.mem.writeInt(u32, n.label_buf[0..4], new_idx, .little);
        } else {
            const old_idx = std.mem.readInt(u32, n.label_buf[0..4], .little);
            if (extClass(old_len) == extClass(src.len)) {
                switch (extClass(src.len)) {
                    0 => @memcpy(self.ext16.at(old_idx).data[0..src.len], src),
                    1 => @memcpy(self.ext32.at(old_idx).data[0..src.len], src),
                    2 => @memcpy(self.ext64.at(old_idx).data[0..src.len], src),
                    3 => @memcpy(self.ext128.at(old_idx).data[0..src.len], src),
                    else => @memcpy(self.ext256.at(old_idx).data[0..src.len], src),
                }
                n.rest_len = @intCast(src.len);
            } else {
                const new_idx = try self.allocExtLabel(src);
                n.rest_len = @intCast(src.len);
                std.mem.writeInt(u32, n.label_buf[0..4], new_idx, .little);
                self.freeExtLabel(old_len, old_idx);
            }
        }
    }

    // --------------------------------------------------- Node helpers

    inline fn getRestSlice(self: *const RadixTree, ref: NodeRef) []const u8 {
        return switch (refTag(ref)) {
            .leaf => {
                const n = self.leaves.at(refIdx(ref));
                return self.nodeRestPtr(Leaf, n)[0..n.rest_len];
            },
            .n1 => {
                const n = self.n1s.at(refIdx(ref));
                return self.nodeRestPtr(Node1, n)[0..n.rest_len];
            },
            .n4 => {
                const n = self.n4s.at(refIdx(ref));
                return self.nodeRestPtr(Node4, n)[0..n.rest_len];
            },
            .n16 => {
                const n = self.n16s.at(refIdx(ref));
                return self.nodeRestPtr(Node16, n)[0..n.rest_len];
            },
            .n48 => {
                const n = self.n48s.at(refIdx(ref));
                return self.nodeRestPtr(Node48, n)[0..n.rest_len];
            },
            .n256 => {
                const n = self.n256s.at(refIdx(ref));
                return self.nodeRestPtr(Node256, n)[0..n.rest_len];
            },
            else => unreachable,
        };
    }

    inline fn getSubtreeCount(self: *const RadixTree, ref: NodeRef) u32 {
        return switch (refTag(ref)) {
            .leaf => 1,
            .n1 => self.n1s.at(refIdx(ref)).subtree_count,
            .n4 => self.n4s.at(refIdx(ref)).subtree_count,
            .n16 => self.n16s.at(refIdx(ref)).subtree_count,
            .n48 => self.n48s.at(refIdx(ref)).subtree_count,
            .n256 => self.n256s.at(refIdx(ref)).subtree_count,
            else => unreachable,
        };
    }

    inline fn incSubtreeCount(self: *RadixTree, ref: NodeRef) void {
        switch (refTag(ref)) {
            .n1 => self.n1s.at(refIdx(ref)).subtree_count += 1,
            .n4 => self.n4s.at(refIdx(ref)).subtree_count += 1,
            .n16 => self.n16s.at(refIdx(ref)).subtree_count += 1,
            .n48 => self.n48s.at(refIdx(ref)).subtree_count += 1,
            .n256 => self.n256s.at(refIdx(ref)).subtree_count += 1,
            else => unreachable,
        }
    }

    inline fn decSubtreeCount(self: *RadixTree, ref: NodeRef) void {
        switch (refTag(ref)) {
            .n1 => self.n1s.at(refIdx(ref)).subtree_count -= 1,
            .n4 => self.n4s.at(refIdx(ref)).subtree_count -= 1,
            .n16 => self.n16s.at(refIdx(ref)).subtree_count -= 1,
            .n48 => self.n48s.at(refIdx(ref)).subtree_count -= 1,
            .n256 => self.n256s.at(refIdx(ref)).subtree_count -= 1,
            else => unreachable,
        }
    }

    inline fn replaceChild(self: *RadixTree, parent: NodeRef, b: u8, new_child: NodeRef) void {
        switch (refTag(parent)) {
            .n1 => {
                self.n1s.at(refIdx(parent)).child = new_child;
            },
            .n4 => {
                const n = self.n4s.at(refIdx(parent));
                const slot = n.findChild(b).?;
                n.children[slot] = new_child;
            },
            .n16 => {
                const n = self.n16s.at(refIdx(parent));
                const slot = n.findChild(b).?;
                n.children[slot] = new_child;
            },
            .n48 => {
                const n = self.n48s.at(refIdx(parent));
                const slot = n.index[b];
                n.children[slot] = new_child;
            },
            .n256 => {
                self.n256s.at(refIdx(parent)).children[b] = new_child;
            },
            else => unreachable,
        }
    }

    fn allocLeaf(self: *RadixTree, value: i64, rest: []const u8) std.mem.Allocator.Error!NodeRef {
        var ext_idx: u32 = 0;
        if (rest.len > Leaf.INLINE_CAP) {
            ext_idx = try self.allocExtLabel(rest);
        }
        errdefer if (rest.len > Leaf.INLINE_CAP) self.freeExtLabel(rest.len, ext_idx);
        const idx = try self.leaves.allocSlot(self.allocator);
        const leaf = self.leaves.at(idx);
        leaf.value = value;
        leaf.rest_len = @intCast(rest.len);
        if (rest.len <= Leaf.INLINE_CAP) {
            if (rest.len != 0) @memcpy(leaf.label_buf[0..rest.len], rest);
        } else {
            std.mem.writeInt(u32, leaf.label_buf[0..4], ext_idx, .little);
        }
        return makeRef(.leaf, idx);
    }

    fn splitEdge(
        self: *RadixTree,
        cur: NodeRef,
        rest: []const u8,
        lcp: usize,
        key: []const u8,
        pos: usize,
        value: i64,
        rc: *[256]NodeRef,
        b0: u8,
        path: []const NodeRef,
        parent_byte: u8,
    ) std.mem.Allocator.Error!bool {
        const rlen = rest.len;
        var saved_rest: [255]u8 = undefined;
        @memcpy(saved_rest[0..rlen], rest);
        const old_branch_byte = saved_rest[lcp];
        const prefix_rest = saved_rest[0..lcp];
        const suffix_rest = saved_rest[lcp + 1 .. rlen];
        const cur_sub = self.getSubtreeCount(cur);

        if (pos + lcp == key.len) {
            const split_idx = try self.n1s.allocSlot(self.allocator);
            errdefer self.n1s.freeSlot(split_idx);
            try self.initNodeLabel(Node1, self.n1s.at(split_idx), prefix_rest);
            errdefer self.freeNodeExtLabel(Node1, self.n1s.at(split_idx));

            try self.replaceNodeLabel(cur, suffix_rest);

            const split = self.n1s.at(split_idx);
            split.value = value;
            split.subtree_count = cur_sub + 1;
            split.child = cur;
            split.child_key = old_branch_byte;
            split.has_value = 1;

            const split_ref = makeRef(.n1, split_idx);
            if (path.len == 0) {
                rc[b0] = split_ref;
            } else {
                self.replaceChild(path[path.len - 1], parent_byte, split_ref);
            }
        } else {
            const new_branch_byte = key[pos + lcp];
            const leaf_ref = try self.allocLeaf(value, key[pos + lcp + 1 ..]);
            errdefer {
                const l = self.leaves.at(refIdx(leaf_ref));
                self.freeNodeExtLabel(Leaf, l);
                self.leaves.freeSlot(refIdx(leaf_ref));
            }

            const split_idx = try self.n4s.allocSlot(self.allocator);
            errdefer self.n4s.freeSlot(split_idx);
            try self.initNodeLabel(Node4, self.n4s.at(split_idx), prefix_rest);
            errdefer self.freeNodeExtLabel(Node4, self.n4s.at(split_idx));

            try self.replaceNodeLabel(cur, suffix_rest);

            const split = self.n4s.at(split_idx);
            split.value = 0;
            split.subtree_count = cur_sub + 1;
            split.has_value = 0;
            split._pad = 0;
            split.num_children = 2;
            if (old_branch_byte < new_branch_byte) {
                split.keys[0] = old_branch_byte;
                split.children[0] = cur;
                split.keys[1] = new_branch_byte;
                split.children[1] = leaf_ref;
            } else {
                split.keys[0] = new_branch_byte;
                split.children[0] = leaf_ref;
                split.keys[1] = old_branch_byte;
                split.children[1] = cur;
            }

            const split_ref = makeRef(.n4, split_idx);
            if (path.len == 0) {
                rc[b0] = split_ref;
            } else {
                self.replaceChild(path[path.len - 1], parent_byte, split_ref);
            }
        }

        for (path) |anc| self.incSubtreeCount(anc);
        self.total_len += 1;
        return true;
    }

    fn addChildAndInc(self: *RadixTree, cur: NodeRef, b: u8, child_ref: NodeRef) std.mem.Allocator.Error!NodeRef {
        switch (refTag(cur)) {
            .leaf => {
                const old_idx = refIdx(cur);
                const new_idx = try self.n1s.allocSlot(self.allocator);
                errdefer self.n1s.freeSlot(new_idx);
                const old = self.leaves.at(old_idx);
                const dst = self.n1s.at(new_idx);
                try self.transferLabel(Leaf, old, Node1, dst);
                dst.value = old.value;
                dst.subtree_count = 2;
                dst.child = child_ref;
                dst.child_key = b;
                dst.has_value = 1;
                self.leaves.freeSlot(old_idx);
                return makeRef(.n1, new_idx);
            },
            .n1 => {
                const old_idx = refIdx(cur);
                const new_idx = try self.n4s.allocSlot(self.allocator);
                errdefer self.n4s.freeSlot(new_idx);
                const old = self.n1s.at(old_idx);
                const dst = self.n4s.at(new_idx);
                try self.transferLabel(Node1, old, Node4, dst);
                dst.value = old.value;
                dst.subtree_count = old.subtree_count + 1;
                dst.has_value = old.has_value;
                dst._pad = 0;
                dst.num_children = 2;
                if (old.child_key < b) {
                    dst.keys[0] = old.child_key;
                    dst.children[0] = old.child;
                    dst.keys[1] = b;
                    dst.children[1] = child_ref;
                } else {
                    dst.keys[0] = b;
                    dst.children[0] = child_ref;
                    dst.keys[1] = old.child_key;
                    dst.children[1] = old.child;
                }
                self.n1s.freeSlot(old_idx);
                return makeRef(.n4, new_idx);
            },
            .n4 => {
                const old_idx = refIdx(cur);
                const old = self.n4s.at(old_idx);
                if (old.num_children < 4) {
                    old.insertSorted(b, child_ref);
                    old.subtree_count += 1;
                    return cur;
                }
                const new_idx = try self.n16s.allocSlot(self.allocator);
                errdefer self.n16s.freeSlot(new_idx);
                const dst = self.n16s.at(new_idx);
                try self.transferLabel(Node4, old, Node16, dst);
                dst.value = old.value;
                dst.subtree_count = old.subtree_count + 1;
                dst.has_value = old.has_value;
                dst._pad = 0;
                dst.num_children = 4;
                dst.keys[0..4].* = old.keys;
                dst.children[0..4].* = old.children;
                dst.insertSorted(b, child_ref);
                self.n4s.freeSlot(old_idx);
                return makeRef(.n16, new_idx);
            },
            .n16 => {
                const old_idx = refIdx(cur);
                const old = self.n16s.at(old_idx);
                if (old.num_children < 16) {
                    old.insertSorted(b, child_ref);
                    old.subtree_count += 1;
                    return cur;
                }
                const new_idx = try self.n48s.allocSlot(self.allocator);
                errdefer self.n48s.freeSlot(new_idx);
                const dst = self.n48s.at(new_idx);
                try self.transferLabel(Node16, old, Node48, dst);
                dst.value = old.value;
                dst.subtree_count = old.subtree_count + 1;
                dst.has_value = old.has_value;
                dst._pad = 0;
                dst.num_children = 16;
                dst.used_slots = (@as(u64, 1) << 16) - 1;
                dst.bitmap = .{ 0, 0, 0, 0 };
                @memset(&dst.index, 0xFF);
                for (0..16) |i| {
                    const kb = old.keys[i];
                    dst.index[kb] = @intCast(i);
                    dst.children[i] = old.children[i];
                    setBit(&dst.bitmap, kb);
                }
                dst.addChild(b, child_ref);
                self.n16s.freeSlot(old_idx);
                return makeRef(.n48, new_idx);
            },
            .n48 => {
                const old_idx = refIdx(cur);
                const old = self.n48s.at(old_idx);
                if (old.num_children < 48) {
                    old.addChild(b, child_ref);
                    old.subtree_count += 1;
                    return cur;
                }
                const new_idx = try self.n256s.allocSlot(self.allocator);
                errdefer self.n256s.freeSlot(new_idx);
                const dst = self.n256s.at(new_idx);
                try self.transferLabel(Node48, old, Node256, dst);
                dst.value = old.value;
                dst.subtree_count = old.subtree_count + 1;
                dst.has_value = old.has_value;
                dst.num_children = 48;
                dst.bitmap = old.bitmap;
                @memset(&dst.children, NULL_REF);
                for (0..4) |wi| {
                    var w = old.bitmap[wi];
                    while (w != 0) {
                        const bit: usize = @ctz(w);
                        w &= w - 1;
                        const kb: usize = (wi << 6) | bit;
                        dst.children[kb] = old.children[old.index[kb]];
                    }
                }
                dst.addChild(b, child_ref);
                self.n48s.freeSlot(old_idx);
                return makeRef(.n256, new_idx);
            },
            .n256 => {
                const n = self.n256s.at(refIdx(cur));
                n.addChild(b, child_ref);
                n.subtree_count += 1;
                return cur;
            },
            else => unreachable,
        }
    }

    fn deleteLeaf(
        self: *RadixTree,
        cur: NodeRef,
        rc: *[256]NodeRef,
        b0: u8,
        path: []const RemoveStep,
    ) std.mem.Allocator.Error!bool {
        const leaf_idx = refIdx(cur);
        if (path.len == 0) {
            self.freeNodeExtLabel(Leaf, self.leaves.at(leaf_idx));
            self.leaves.freeSlot(leaf_idx);
            rc[b0] = NULL_REF;
            clearBit(&self.root_bitmap, b0);
            self.total_len -= 1;
            return true;
        }

        const p_step = path[path.len - 1];
        const p_ref = p_step.ref;
        const p_byte = p_step.byte;

        switch (refTag(p_ref)) {
            .n1 => {
                const p_idx = refIdx(p_ref);
                const p = self.n1s.at(p_idx);
                const leaf = self.leaves.at(leaf_idx);
                self.freeNodeExtLabel(Leaf, leaf);
                leaf.value = p.value;
                self.transferLabel(Node1, p, Leaf, leaf) catch unreachable;
                self.n1s.freeSlot(p_idx);

                if (path.len == 1) {
                    rc[b0] = cur;
                } else {
                    self.replaceChild(path[path.len - 2].ref, path[path.len - 2].byte, cur);
                }
                for (path[0 .. path.len - 1]) |s| self.decSubtreeCount(s.ref);
                self.total_len -= 1;
                return true;
            },
            .n4 => {
                const p_idx = refIdx(p_ref);
                const p = self.n4s.at(p_idx);
                const slot = p.findChild(p_byte).?;
                if (p.num_children > 2) {
                    p.removeAt(slot);
                    p.subtree_count -= 1;
                    self.freeNodeExtLabel(Leaf, self.leaves.at(leaf_idx));
                    self.leaves.freeSlot(leaf_idx);
                    for (path[0 .. path.len - 1]) |s| self.decSubtreeCount(s.ref);
                    self.total_len -= 1;
                    return true;
                }
                const other_slot = 1 - slot;
                const rem_byte = p.keys[other_slot];
                const rem_child = p.children[other_slot];

                if (p.has_value != 0) {
                    const new_idx = try self.n1s.allocSlot(self.allocator);
                    errdefer self.n1s.freeSlot(new_idx);
                    const p_now = self.n4s.at(p_idx);
                    const dst = self.n1s.at(new_idx);
                    try self.transferLabel(Node4, p_now, Node1, dst);
                    dst.value = p_now.value;
                    dst.subtree_count = p_now.subtree_count - 1;
                    dst.child = rem_child;
                    dst.child_key = rem_byte;
                    dst.has_value = 1;

                    self.n4s.freeSlot(p_idx);
                    self.freeNodeExtLabel(Leaf, self.leaves.at(leaf_idx));
                    self.leaves.freeSlot(leaf_idx);

                    const new_ref = makeRef(.n1, new_idx);
                    if (path.len == 1) {
                        rc[b0] = new_ref;
                    } else {
                        self.replaceChild(path[path.len - 2].ref, path[path.len - 2].byte, new_ref);
                    }
                } else {
                    var merged: [255]u8 = undefined;
                    const p_rest = self.nodeRestPtr(Node4, p)[0..p.rest_len];
                    const rem_rest = self.getRestSlice(rem_child);
                    @memcpy(merged[0..p_rest.len], p_rest);
                    merged[p_rest.len] = rem_byte;
                    @memcpy(merged[p_rest.len + 1 .. p_rest.len + 1 + rem_rest.len], rem_rest);
                    const merged_len = p_rest.len + 1 + rem_rest.len;

                    try self.replaceNodeLabel(rem_child, merged[0..merged_len]);

                    self.freeNodeExtLabel(Node4, self.n4s.at(p_idx));
                    self.n4s.freeSlot(p_idx);
                    self.freeNodeExtLabel(Leaf, self.leaves.at(leaf_idx));
                    self.leaves.freeSlot(leaf_idx);

                    if (path.len == 1) {
                        rc[b0] = rem_child;
                    } else {
                        self.replaceChild(path[path.len - 2].ref, path[path.len - 2].byte, rem_child);
                    }
                }
                for (path[0 .. path.len - 1]) |s| self.decSubtreeCount(s.ref);
                self.total_len -= 1;
                return true;
            },
            .n16 => {
                const p_idx = refIdx(p_ref);
                const p = self.n16s.at(p_idx);
                const slot = p.findChild(p_byte).?;
                if (p.num_children > 4) {
                    p.removeAt(slot);
                    p.subtree_count -= 1;
                    self.freeNodeExtLabel(Leaf, self.leaves.at(leaf_idx));
                    self.leaves.freeSlot(leaf_idx);
                } else {
                    const new_idx = try self.n4s.allocSlot(self.allocator);
                    errdefer self.n4s.freeSlot(new_idx);
                    const p_now = self.n16s.at(p_idx);
                    const dst = self.n4s.at(new_idx);
                    try self.transferLabel(Node16, p_now, Node4, dst);
                    dst.value = p_now.value;
                    dst.subtree_count = p_now.subtree_count - 1;
                    dst.has_value = p_now.has_value;
                    dst._pad = 0;
                    var k: usize = 0;
                    for (0..p_now.num_children) |i| {
                        if (i == slot) continue;
                        dst.keys[k] = p_now.keys[i];
                        dst.children[k] = p_now.children[i];
                        k += 1;
                    }
                    dst.num_children = @intCast(k);

                    self.n16s.freeSlot(p_idx);
                    self.freeNodeExtLabel(Leaf, self.leaves.at(leaf_idx));
                    self.leaves.freeSlot(leaf_idx);

                    const new_ref = makeRef(.n4, new_idx);
                    if (path.len == 1) {
                        rc[b0] = new_ref;
                    } else {
                        self.replaceChild(path[path.len - 2].ref, path[path.len - 2].byte, new_ref);
                    }
                }
                for (path[0 .. path.len - 1]) |s| self.decSubtreeCount(s.ref);
                self.total_len -= 1;
                return true;
            },
            .n48 => {
                const p_idx = refIdx(p_ref);
                const p = self.n48s.at(p_idx);
                if (p.num_children > 13) {
                    p.removeChild(p_byte);
                    p.subtree_count -= 1;
                    self.freeNodeExtLabel(Leaf, self.leaves.at(leaf_idx));
                    self.leaves.freeSlot(leaf_idx);
                } else {
                    const new_idx = try self.n16s.allocSlot(self.allocator);
                    errdefer self.n16s.freeSlot(new_idx);
                    const p_now = self.n48s.at(p_idx);
                    const dst = self.n16s.at(new_idx);
                    try self.transferLabel(Node48, p_now, Node16, dst);
                    dst.value = p_now.value;
                    dst.subtree_count = p_now.subtree_count - 1;
                    dst.has_value = p_now.has_value;
                    dst._pad = 0;
                    var k: usize = 0;
                    for (0..4) |wi| {
                        var bm = p_now.bitmap[wi];
                        while (bm != 0) {
                            const bit: usize = @ctz(bm);
                            bm &= bm - 1;
                            const kb: u8 = @intCast((wi << 6) | bit);
                            if (kb == p_byte) continue;
                            dst.keys[k] = kb;
                            dst.children[k] = p_now.children[p_now.index[kb]];
                            k += 1;
                        }
                    }
                    dst.num_children = @intCast(k);

                    self.n48s.freeSlot(p_idx);
                    self.freeNodeExtLabel(Leaf, self.leaves.at(leaf_idx));
                    self.leaves.freeSlot(leaf_idx);

                    const new_ref = makeRef(.n16, new_idx);
                    if (path.len == 1) {
                        rc[b0] = new_ref;
                    } else {
                        self.replaceChild(path[path.len - 2].ref, path[path.len - 2].byte, new_ref);
                    }
                }
                for (path[0 .. path.len - 1]) |s| self.decSubtreeCount(s.ref);
                self.total_len -= 1;
                return true;
            },
            .n256 => {
                const p_idx = refIdx(p_ref);
                const p = self.n256s.at(p_idx);
                if (p.num_children > 37) {
                    p.removeChild(p_byte);
                    p.subtree_count -= 1;
                    self.freeNodeExtLabel(Leaf, self.leaves.at(leaf_idx));
                    self.leaves.freeSlot(leaf_idx);
                } else {
                    const new_idx = try self.n48s.allocSlot(self.allocator);
                    errdefer self.n48s.freeSlot(new_idx);
                    const p_now = self.n256s.at(p_idx);
                    const dst = self.n48s.at(new_idx);
                    try self.transferLabel(Node256, p_now, Node48, dst);
                    dst.value = p_now.value;
                    dst.subtree_count = p_now.subtree_count - 1;
                    dst.has_value = p_now.has_value;
                    dst._pad = 0;
                    dst.bitmap = .{ 0, 0, 0, 0 };
                    @memset(&dst.index, 0xFF);
                    var k: usize = 0;
                    for (0..4) |wi| {
                        var bm = p_now.bitmap[wi];
                        while (bm != 0) {
                            const bit: usize = @ctz(bm);
                            bm &= bm - 1;
                            const kb: u8 = @intCast((wi << 6) | bit);
                            if (kb == p_byte) continue;
                            dst.index[kb] = @intCast(k);
                            dst.children[k] = p_now.children[kb];
                            setBit(&dst.bitmap, kb);
                            k += 1;
                        }
                    }
                    dst.num_children = @intCast(k);
                    dst.used_slots = (@as(u64, 1) << @as(u6, @intCast(k))) - 1;

                    self.n256s.freeSlot(p_idx);
                    self.freeNodeExtLabel(Leaf, self.leaves.at(leaf_idx));
                    self.leaves.freeSlot(leaf_idx);

                    const new_ref = makeRef(.n48, new_idx);
                    if (path.len == 1) {
                        rc[b0] = new_ref;
                    } else {
                        self.replaceChild(path[path.len - 2].ref, path[path.len - 2].byte, new_ref);
                    }
                }
                for (path[0 .. path.len - 1]) |s| self.decSubtreeCount(s.ref);
                self.total_len -= 1;
                return true;
            },
            else => unreachable,
        }
    }

    // --------------------------------------------------- Public API

    pub inline fn len(self: *const RadixTree) usize {
        return self.total_len;
    }

    pub fn get(self: *const RadixTree, key: []const u8) ?i64 {
        if (key.len == 0) {
            return if (self.root_has_value) self.root_value else null;
        }
        const rc = self.root_children orelse return null;
        var cur = rc[key[0]];
        if (cur == NULL_REF) return null;
        var pos: usize = 1;

        while (true) {
            switch (refTag(cur)) {
                .leaf => {
                    const n = self.leaves.at(refIdx(cur));
                    const rlen: usize = n.rest_len;
                    if (key.len - pos != rlen) return null;
                    if (rlen == 0 or eqlBytes(key.ptr + pos, self.nodeRestPtr(Leaf, n), rlen)) {
                        return n.value;
                    }
                    return null;
                },
                .n1 => {
                    const n = self.n1s.at(refIdx(cur));
                    const rlen: usize = n.rest_len;
                    if (rlen != 0) {
                        if (key.len - pos < rlen) return null;
                        if (!eqlBytes(key.ptr + pos, self.nodeRestPtr(Node1, n), rlen)) return null;
                        pos += rlen;
                    }
                    if (pos == key.len) return if (n.has_value != 0) n.value else null;
                    if (key[pos] != n.child_key) return null;
                    cur = n.child;
                    pos += 1;
                },
                .n4 => {
                    const n = self.n4s.at(refIdx(cur));
                    const rlen: usize = n.rest_len;
                    if (rlen != 0) {
                        if (key.len - pos < rlen) return null;
                        if (!eqlBytes(key.ptr + pos, self.nodeRestPtr(Node4, n), rlen)) return null;
                        pos += rlen;
                    }
                    if (pos == key.len) return if (n.has_value != 0) n.value else null;
                    const slot = n.findChild(key[pos]) orelse return null;
                    cur = n.children[slot];
                    pos += 1;
                },
                .n16 => {
                    const n = self.n16s.at(refIdx(cur));
                    const rlen: usize = n.rest_len;
                    if (rlen != 0) {
                        if (key.len - pos < rlen) return null;
                        if (!eqlBytes(key.ptr + pos, self.nodeRestPtr(Node16, n), rlen)) return null;
                        pos += rlen;
                    }
                    if (pos == key.len) return if (n.has_value != 0) n.value else null;
                    const slot = n.findChild(key[pos]) orelse return null;
                    cur = n.children[slot];
                    pos += 1;
                },
                .n48 => {
                    const n = self.n48s.at(refIdx(cur));
                    const rlen: usize = n.rest_len;
                    if (rlen != 0) {
                        if (key.len - pos < rlen) return null;
                        if (!eqlBytes(key.ptr + pos, self.nodeRestPtr(Node48, n), rlen)) return null;
                        pos += rlen;
                    }
                    if (pos == key.len) return if (n.has_value != 0) n.value else null;
                    const slot = n.index[key[pos]];
                    if (slot == 0xFF) return null;
                    cur = n.children[slot];
                    pos += 1;
                },
                .n256 => {
                    const n = self.n256s.at(refIdx(cur));
                    const rlen: usize = n.rest_len;
                    if (rlen != 0) {
                        if (key.len - pos < rlen) return null;
                        if (!eqlBytes(key.ptr + pos, self.nodeRestPtr(Node256, n), rlen)) return null;
                        pos += rlen;
                    }
                    if (pos == key.len) return if (n.has_value != 0) n.value else null;
                    const ch = n.children[key[pos]];
                    if (ch == NULL_REF) return null;
                    cur = ch;
                    pos += 1;
                },
                else => unreachable,
            }
        }
    }

    pub fn longestPrefix(self: *const RadixTree, key: []const u8) ?Match {
        var best: ?Match = if (self.root_has_value) .{ .length = 0, .value = self.root_value } else null;
        if (key.len == 0) return best;
        const rc = self.root_children orelse return best;
        var cur = rc[key[0]];
        if (cur == NULL_REF) return best;
        var pos: usize = 1;

        while (true) {
            switch (refTag(cur)) {
                .leaf => {
                    const n = self.leaves.at(refIdx(cur));
                    const rlen: usize = n.rest_len;
                    if (key.len - pos >= rlen and (rlen == 0 or eqlBytes(key.ptr + pos, self.nodeRestPtr(Leaf, n), rlen))) {
                        return .{ .length = pos + rlen, .value = n.value };
                    }
                    return best;
                },
                .n1 => {
                    const n = self.n1s.at(refIdx(cur));
                    const rlen: usize = n.rest_len;
                    if (rlen != 0) {
                        if (key.len - pos < rlen) return best;
                        if (!eqlBytes(key.ptr + pos, self.nodeRestPtr(Node1, n), rlen)) return best;
                        pos += rlen;
                    }
                    if (n.has_value != 0) best = .{ .length = pos, .value = n.value };
                    if (pos == key.len) return best;
                    if (key[pos] != n.child_key) return best;
                    cur = n.child;
                    pos += 1;
                },
                .n4 => {
                    const n = self.n4s.at(refIdx(cur));
                    const rlen: usize = n.rest_len;
                    if (rlen != 0) {
                        if (key.len - pos < rlen) return best;
                        if (!eqlBytes(key.ptr + pos, self.nodeRestPtr(Node4, n), rlen)) return best;
                        pos += rlen;
                    }
                    if (n.has_value != 0) best = .{ .length = pos, .value = n.value };
                    if (pos == key.len) return best;
                    const slot = n.findChild(key[pos]) orelse return best;
                    cur = n.children[slot];
                    pos += 1;
                },
                .n16 => {
                    const n = self.n16s.at(refIdx(cur));
                    const rlen: usize = n.rest_len;
                    if (rlen != 0) {
                        if (key.len - pos < rlen) return best;
                        if (!eqlBytes(key.ptr + pos, self.nodeRestPtr(Node16, n), rlen)) return best;
                        pos += rlen;
                    }
                    if (n.has_value != 0) best = .{ .length = pos, .value = n.value };
                    if (pos == key.len) return best;
                    const slot = n.findChild(key[pos]) orelse return best;
                    cur = n.children[slot];
                    pos += 1;
                },
                .n48 => {
                    const n = self.n48s.at(refIdx(cur));
                    const rlen: usize = n.rest_len;
                    if (rlen != 0) {
                        if (key.len - pos < rlen) return best;
                        if (!eqlBytes(key.ptr + pos, self.nodeRestPtr(Node48, n), rlen)) return best;
                        pos += rlen;
                    }
                    if (n.has_value != 0) best = .{ .length = pos, .value = n.value };
                    if (pos == key.len) return best;
                    const slot = n.index[key[pos]];
                    if (slot == 0xFF) return best;
                    cur = n.children[slot];
                    pos += 1;
                },
                .n256 => {
                    const n = self.n256s.at(refIdx(cur));
                    const rlen: usize = n.rest_len;
                    if (rlen != 0) {
                        if (key.len - pos < rlen) return best;
                        if (!eqlBytes(key.ptr + pos, self.nodeRestPtr(Node256, n), rlen)) return best;
                        pos += rlen;
                    }
                    if (n.has_value != 0) best = .{ .length = pos, .value = n.value };
                    if (pos == key.len) return best;
                    const ch = n.children[key[pos]];
                    if (ch == NULL_REF) return best;
                    cur = ch;
                    pos += 1;
                },
                else => unreachable,
            }
        }
    }

    inline fn findPrefixSubtree(self: *const RadixTree, prefix: []const u8) NodeRef {
        const rc = self.root_children orelse return NULL_REF;
        var cur = rc[prefix[0]];
        if (cur == NULL_REF) return NULL_REF;
        var pos: usize = 1;

        while (true) {
            const rem = prefix.len - pos;
            switch (refTag(cur)) {
                .leaf => {
                    const n = self.leaves.at(refIdx(cur));
                    const rlen: usize = n.rest_len;
                    if (rem > rlen) return NULL_REF;
                    if (rem == 0 or eqlBytes(prefix.ptr + pos, self.nodeRestPtr(Leaf, n), rem)) {
                        return cur;
                    }
                    return NULL_REF;
                },
                .n1 => {
                    const n = self.n1s.at(refIdx(cur));
                    const rlen: usize = n.rest_len;
                    if (rem <= rlen) {
                        return if (rem == 0 or eqlBytes(prefix.ptr + pos, self.nodeRestPtr(Node1, n), rem)) cur else NULL_REF;
                    }
                    if (rlen != 0 and !eqlBytes(prefix.ptr + pos, self.nodeRestPtr(Node1, n), rlen)) return NULL_REF;
                    pos += rlen;
                    if (prefix[pos] != n.child_key) return NULL_REF;
                    cur = n.child;
                    pos += 1;
                },
                .n4 => {
                    const n = self.n4s.at(refIdx(cur));
                    const rlen: usize = n.rest_len;
                    if (rem <= rlen) {
                        return if (rem == 0 or eqlBytes(prefix.ptr + pos, self.nodeRestPtr(Node4, n), rem)) cur else NULL_REF;
                    }
                    if (rlen != 0 and !eqlBytes(prefix.ptr + pos, self.nodeRestPtr(Node4, n), rlen)) return NULL_REF;
                    pos += rlen;
                    const slot = n.findChild(prefix[pos]) orelse return NULL_REF;
                    cur = n.children[slot];
                    pos += 1;
                },
                .n16 => {
                    const n = self.n16s.at(refIdx(cur));
                    const rlen: usize = n.rest_len;
                    if (rem <= rlen) {
                        return if (rem == 0 or eqlBytes(prefix.ptr + pos, self.nodeRestPtr(Node16, n), rem)) cur else NULL_REF;
                    }
                    if (rlen != 0 and !eqlBytes(prefix.ptr + pos, self.nodeRestPtr(Node16, n), rlen)) return NULL_REF;
                    pos += rlen;
                    const slot = n.findChild(prefix[pos]) orelse return NULL_REF;
                    cur = n.children[slot];
                    pos += 1;
                },
                .n48 => {
                    const n = self.n48s.at(refIdx(cur));
                    const rlen: usize = n.rest_len;
                    if (rem <= rlen) {
                        return if (rem == 0 or eqlBytes(prefix.ptr + pos, self.nodeRestPtr(Node48, n), rem)) cur else NULL_REF;
                    }
                    if (rlen != 0 and !eqlBytes(prefix.ptr + pos, self.nodeRestPtr(Node48, n), rlen)) return NULL_REF;
                    pos += rlen;
                    const slot = n.index[prefix[pos]];
                    if (slot == 0xFF) return NULL_REF;
                    cur = n.children[slot];
                    pos += 1;
                },
                .n256 => {
                    const n = self.n256s.at(refIdx(cur));
                    const rlen: usize = n.rest_len;
                    if (rem <= rlen) {
                        return if (rem == 0 or eqlBytes(prefix.ptr + pos, self.nodeRestPtr(Node256, n), rem)) cur else NULL_REF;
                    }
                    if (rlen != 0 and !eqlBytes(prefix.ptr + pos, self.nodeRestPtr(Node256, n), rlen)) return NULL_REF;
                    pos += rlen;
                    const ch = n.children[prefix[pos]];
                    if (ch == NULL_REF) return NULL_REF;
                    cur = ch;
                    pos += 1;
                },
                else => unreachable,
            }
        }
    }

    pub fn prefixCount(self: *const RadixTree, prefix: []const u8) usize {
        if (prefix.len == 0) return self.total_len;
        const sub = self.findPrefixSubtree(prefix);
        if (sub == NULL_REF) return 0;
        return self.getSubtreeCount(sub);
    }

    pub fn prefixValues(self: *const RadixTree, prefix: []const u8, out_values: []i64) usize {
        const limit = out_values.len;
        if (limit == 0) return 0;

        if (prefix.len == 0) {
            var w: usize = 0;
            if (self.root_has_value) {
                out_values[0] = self.root_value;
                w = 1;
                if (w == limit) return w;
            }
            const rc = self.root_children orelse return w;
            if (self.total_len <= limit) {
                for (0..4) |wi| {
                    var bm = self.root_bitmap[wi];
                    while (bm != 0) {
                        const bit: usize = @ctz(bm);
                        bm &= bm - 1;
                        const ch = rc[(wi << 6) | bit];
                        if (refTag(ch) == .leaf) {
                            out_values[w] = self.leaves.at(refIdx(ch)).value;
                            w += 1;
                        } else {
                            w = self.collectAll(ch, out_values.ptr, w);
                        }
                    }
                }
            } else {
                for (0..4) |wi| {
                    var bm = self.root_bitmap[wi];
                    while (bm != 0) {
                        const bit: usize = @ctz(bm);
                        bm &= bm - 1;
                        const ch = rc[(wi << 6) | bit];
                        if (refTag(ch) == .leaf) {
                            out_values[w] = self.leaves.at(refIdx(ch)).value;
                            w += 1;
                        } else {
                            w = self.collectLimited(ch, out_values.ptr, w, limit);
                        }
                        if (w == limit) return w;
                    }
                }
            }
            return w;
        }

        const sub = self.findPrefixSubtree(prefix);
        if (sub == NULL_REF) return 0;
        if (refTag(sub) == .leaf) {
            out_values[0] = self.leaves.at(refIdx(sub)).value;
            return 1;
        }
        if (self.getSubtreeCount(sub) <= limit) {
            return self.collectAll(sub, out_values.ptr, 0);
        } else {
            return self.collectLimited(sub, out_values.ptr, 0, limit);
        }
    }

    fn collectAll(self: *const RadixTree, ref: NodeRef, out: [*]i64, w0: usize) usize {
        var w = w0;
        switch (refTag(ref)) {
            .leaf => {
                out[w] = self.leaves.at(refIdx(ref)).value;
                return w + 1;
            },
            .n1 => {
                const n = self.n1s.at(refIdx(ref));
                if (n.has_value != 0) {
                    out[w] = n.value;
                    w += 1;
                }
                const ch = n.child;
                if (refTag(ch) == .leaf) {
                    out[w] = self.leaves.at(refIdx(ch)).value;
                    return w + 1;
                }
                return self.collectAll(ch, out, w);
            },
            .n4 => {
                const n = self.n4s.at(refIdx(ref));
                if (n.has_value != 0) {
                    out[w] = n.value;
                    w += 1;
                }
                const count: usize = n.num_children;
                const leaves = self.leaves.items;
                for (0..count) |i| {
                    const ch = n.children[i];
                    if (refTag(ch) == .leaf) {
                        @prefetch(&leaves[refIdx(ch)], .{ .rw = .read, .locality = 1, .cache = .data });
                    }
                }
                for (0..count) |i| {
                    const ch = n.children[i];
                    if (refTag(ch) == .leaf) {
                        out[w] = leaves[refIdx(ch)].value;
                        w += 1;
                    } else {
                        w = self.collectAll(ch, out, w);
                    }
                }
                return w;
            },
            .n16 => {
                const n = self.n16s.at(refIdx(ref));
                if (n.has_value != 0) {
                    out[w] = n.value;
                    w += 1;
                }
                const count: usize = n.num_children;
                const leaves = self.leaves.items;
                const pf_dist: usize = 4;
                var pf: usize = 0;
                while (pf < count and pf < pf_dist) : (pf += 1) {
                    const pch = n.children[pf];
                    if (refTag(pch) == .leaf) {
                        @prefetch(&leaves[refIdx(pch)], .{ .rw = .read, .locality = 1, .cache = .data });
                    }
                }
                for (0..count) |i| {
                    if (i + pf_dist < count) {
                        const pch = n.children[i + pf_dist];
                        if (refTag(pch) == .leaf) {
                            @prefetch(&leaves[refIdx(pch)], .{ .rw = .read, .locality = 1, .cache = .data });
                        }
                    }
                    const ch = n.children[i];
                    if (refTag(ch) == .leaf) {
                        out[w] = leaves[refIdx(ch)].value;
                        w += 1;
                    } else {
                        w = self.collectAll(ch, out, w);
                    }
                }
                return w;
            },
            .n48 => {
                const n = self.n48s.at(refIdx(ref));
                if (n.has_value != 0) {
                    out[w] = n.value;
                    w += 1;
                }
                const leaves = self.leaves.items;
                for (0..4) |wi| {
                    var bm = n.bitmap[wi];
                    while (bm != 0) {
                        const bit: usize = @ctz(bm);
                        bm &= bm - 1;
                        const ch = n.children[n.index[(wi << 6) | bit]];
                        if (refTag(ch) == .leaf) {
                            out[w] = leaves[refIdx(ch)].value;
                            w += 1;
                        } else {
                            w = self.collectAll(ch, out, w);
                        }
                    }
                }
                return w;
            },
            .n256 => {
                const n = self.n256s.at(refIdx(ref));
                if (n.has_value != 0) {
                    out[w] = n.value;
                    w += 1;
                }
                const leaves = self.leaves.items;
                for (0..4) |wi| {
                    var bm = n.bitmap[wi];
                    while (bm != 0) {
                        const bit: usize = @ctz(bm);
                        bm &= bm - 1;
                        const ch = n.children[(wi << 6) | bit];
                        if (refTag(ch) == .leaf) {
                            out[w] = leaves[refIdx(ch)].value;
                            w += 1;
                        } else {
                            w = self.collectAll(ch, out, w);
                        }
                    }
                }
                return w;
            },
            else => unreachable,
        }
    }

    fn collectLimited(self: *const RadixTree, ref: NodeRef, out: [*]i64, w0: usize, limit: usize) usize {
        var w = w0;
        switch (refTag(ref)) {
            .leaf => {
                out[w] = self.leaves.at(refIdx(ref)).value;
                return w + 1;
            },
            .n1 => {
                const n = self.n1s.at(refIdx(ref));
                if (n.has_value != 0) {
                    out[w] = n.value;
                    w += 1;
                    if (w == limit) return w;
                }
                const ch = n.child;
                if (refTag(ch) == .leaf) {
                    out[w] = self.leaves.at(refIdx(ch)).value;
                    return w + 1;
                }
                return self.collectLimited(ch, out, w, limit);
            },
            .n4 => {
                const n = self.n4s.at(refIdx(ref));
                if (n.has_value != 0) {
                    out[w] = n.value;
                    w += 1;
                    if (w == limit) return w;
                }
                const count: usize = n.num_children;
                const leaves = self.leaves.items;
                const pf_n = @min(count, limit - w);
                for (0..pf_n) |i| {
                    const ch = n.children[i];
                    if (refTag(ch) == .leaf) {
                        @prefetch(&leaves[refIdx(ch)], .{ .rw = .read, .locality = 1, .cache = .data });
                    }
                }
                for (0..count) |i| {
                    const ch = n.children[i];
                    if (refTag(ch) == .leaf) {
                        out[w] = leaves[refIdx(ch)].value;
                        w += 1;
                    } else {
                        w = self.collectLimited(ch, out, w, limit);
                    }
                    if (w == limit) return w;
                }
                return w;
            },
            .n16 => {
                const n = self.n16s.at(refIdx(ref));
                if (n.has_value != 0) {
                    out[w] = n.value;
                    w += 1;
                    if (w == limit) return w;
                }
                const count: usize = n.num_children;
                const leaves = self.leaves.items;
                const pf_n = @min(count, limit - w);
                for (0..pf_n) |i| {
                    const ch = n.children[i];
                    if (refTag(ch) == .leaf) {
                        @prefetch(&leaves[refIdx(ch)], .{ .rw = .read, .locality = 1, .cache = .data });
                    }
                }
                for (0..count) |i| {
                    const ch = n.children[i];
                    if (refTag(ch) == .leaf) {
                        out[w] = leaves[refIdx(ch)].value;
                        w += 1;
                    } else {
                        w = self.collectLimited(ch, out, w, limit);
                    }
                    if (w == limit) return w;
                }
                return w;
            },
            .n48 => {
                const n = self.n48s.at(refIdx(ref));
                if (n.has_value != 0) {
                    out[w] = n.value;
                    w += 1;
                    if (w == limit) return w;
                }
                const leaves = self.leaves.items;
                for (0..4) |wi| {
                    var bm = n.bitmap[wi];
                    while (bm != 0) {
                        const bit: usize = @ctz(bm);
                        bm &= bm - 1;
                        const ch = n.children[n.index[(wi << 6) | bit]];
                        if (refTag(ch) == .leaf) {
                            out[w] = leaves[refIdx(ch)].value;
                            w += 1;
                        } else {
                            w = self.collectLimited(ch, out, w, limit);
                        }
                        if (w == limit) return w;
                    }
                }
                return w;
            },
            .n256 => {
                const n = self.n256s.at(refIdx(ref));
                if (n.has_value != 0) {
                    out[w] = n.value;
                    w += 1;
                    if (w == limit) return w;
                }
                const leaves = self.leaves.items;
                for (0..4) |wi| {
                    var bm = n.bitmap[wi];
                    while (bm != 0) {
                        const bit: usize = @ctz(bm);
                        bm &= bm - 1;
                        const ch = n.children[(wi << 6) | bit];
                        if (refTag(ch) == .leaf) {
                            out[w] = leaves[refIdx(ch)].value;
                            w += 1;
                        } else {
                            w = self.collectLimited(ch, out, w, limit);
                        }
                        if (w == limit) return w;
                    }
                }
                return w;
            },
            else => unreachable,
        }
    }

    pub fn insert(self: *RadixTree, key: []const u8, value: i64) std.mem.Allocator.Error!bool {
        if (key.len == 0) {
            if (self.root_has_value) {
                self.root_value = value;
                return false;
            }
            self.root_has_value = true;
            self.root_value = value;
            self.total_len += 1;
            return true;
        }

        const rc = if (self.root_children) |p| p else blk: {
            const p = try self.allocator.create([256]NodeRef);
            @memset(p, NULL_REF);
            self.root_children = p;
            break :blk p;
        };

        const b0 = key[0];
        var cur = rc[b0];
        if (cur == NULL_REF) {
            const leaf_ref = try self.allocLeaf(value, key[1..]);
            rc[b0] = leaf_ref;
            setBit(&self.root_bitmap, b0);
            self.total_len += 1;
            return true;
        }

        var path: [256]NodeRef = undefined;
        var path_len: usize = 0;
        var parent_byte: u8 = b0;
        var pos: usize = 1;

        while (true) {
            switch (refTag(cur)) {
                .leaf => {
                    const n = self.leaves.at(refIdx(cur));
                    const rlen: usize = n.rest_len;
                    if (rlen != 0) {
                        const rest_ptr = self.nodeRestPtr(Leaf, n);
                        const rem = key.len - pos;
                        const lcp = lcpLen(key.ptr + pos, rest_ptr, @min(rem, rlen));
                        if (lcp < rlen) {
                            return self.splitEdge(cur, rest_ptr[0..rlen], lcp, key, pos, value, rc, b0, path[0..path_len], parent_byte);
                        }
                        pos += rlen;
                    }
                    if (pos == key.len) {
                        n.value = value;
                        return false;
                    }
                    const next_byte = key[pos];
                    const leaf_ref = try self.allocLeaf(value, key[pos + 1 ..]);
                    errdefer {
                        const l = self.leaves.at(refIdx(leaf_ref));
                        self.freeNodeExtLabel(Leaf, l);
                        self.leaves.freeSlot(refIdx(leaf_ref));
                    }
                    const new_cur = try self.addChildAndInc(cur, next_byte, leaf_ref);
                    if (path_len == 0) {
                        rc[b0] = new_cur;
                    } else {
                        self.replaceChild(path[path_len - 1], parent_byte, new_cur);
                    }
                    for (path[0..path_len]) |anc| self.incSubtreeCount(anc);
                    self.total_len += 1;
                    return true;
                },
                .n1 => {
                    const n = self.n1s.at(refIdx(cur));
                    const rlen: usize = n.rest_len;
                    if (rlen != 0) {
                        const rest_ptr = self.nodeRestPtr(Node1, n);
                        const rem = key.len - pos;
                        const lcp = lcpLen(key.ptr + pos, rest_ptr, @min(rem, rlen));
                        if (lcp < rlen) {
                            return self.splitEdge(cur, rest_ptr[0..rlen], lcp, key, pos, value, rc, b0, path[0..path_len], parent_byte);
                        }
                        pos += rlen;
                    }
                    if (pos == key.len) {
                        if (n.has_value != 0) {
                            n.value = value;
                            return false;
                        }
                        n.has_value = 1;
                        n.value = value;
                        n.subtree_count += 1;
                        for (path[0..path_len]) |anc| self.incSubtreeCount(anc);
                        self.total_len += 1;
                        return true;
                    }
                    const next_byte = key[pos];
                    if (next_byte == n.child_key) {
                        path[path_len] = cur;
                        path_len += 1;
                        parent_byte = next_byte;
                        cur = n.child;
                        pos += 1;
                        continue;
                    }
                    const leaf_ref = try self.allocLeaf(value, key[pos + 1 ..]);
                    errdefer {
                        const l = self.leaves.at(refIdx(leaf_ref));
                        self.freeNodeExtLabel(Leaf, l);
                        self.leaves.freeSlot(refIdx(leaf_ref));
                    }
                    const new_cur = try self.addChildAndInc(cur, next_byte, leaf_ref);
                    if (path_len == 0) {
                        rc[b0] = new_cur;
                    } else {
                        self.replaceChild(path[path_len - 1], parent_byte, new_cur);
                    }
                    for (path[0..path_len]) |anc| self.incSubtreeCount(anc);
                    self.total_len += 1;
                    return true;
                },
                .n4 => {
                    const n = self.n4s.at(refIdx(cur));
                    const rlen: usize = n.rest_len;
                    if (rlen != 0) {
                        const rest_ptr = self.nodeRestPtr(Node4, n);
                        const rem = key.len - pos;
                        const lcp = lcpLen(key.ptr + pos, rest_ptr, @min(rem, rlen));
                        if (lcp < rlen) {
                            return self.splitEdge(cur, rest_ptr[0..rlen], lcp, key, pos, value, rc, b0, path[0..path_len], parent_byte);
                        }
                        pos += rlen;
                    }
                    if (pos == key.len) {
                        if (n.has_value != 0) {
                            n.value = value;
                            return false;
                        }
                        n.has_value = 1;
                        n.value = value;
                        n.subtree_count += 1;
                        for (path[0..path_len]) |anc| self.incSubtreeCount(anc);
                        self.total_len += 1;
                        return true;
                    }
                    const next_byte = key[pos];
                    if (n.findChild(next_byte)) |slot| {
                        path[path_len] = cur;
                        path_len += 1;
                        parent_byte = next_byte;
                        cur = n.children[slot];
                        pos += 1;
                        continue;
                    }
                    const leaf_ref = try self.allocLeaf(value, key[pos + 1 ..]);
                    errdefer {
                        const l = self.leaves.at(refIdx(leaf_ref));
                        self.freeNodeExtLabel(Leaf, l);
                        self.leaves.freeSlot(refIdx(leaf_ref));
                    }
                    const new_cur = try self.addChildAndInc(cur, next_byte, leaf_ref);
                    if (new_cur != cur) {
                        if (path_len == 0) {
                            rc[b0] = new_cur;
                        } else {
                            self.replaceChild(path[path_len - 1], parent_byte, new_cur);
                        }
                    }
                    for (path[0..path_len]) |anc| self.incSubtreeCount(anc);
                    self.total_len += 1;
                    return true;
                },
                .n16 => {
                    const n = self.n16s.at(refIdx(cur));
                    const rlen: usize = n.rest_len;
                    if (rlen != 0) {
                        const rest_ptr = self.nodeRestPtr(Node16, n);
                        const rem = key.len - pos;
                        const lcp = lcpLen(key.ptr + pos, rest_ptr, @min(rem, rlen));
                        if (lcp < rlen) {
                            return self.splitEdge(cur, rest_ptr[0..rlen], lcp, key, pos, value, rc, b0, path[0..path_len], parent_byte);
                        }
                        pos += rlen;
                    }
                    if (pos == key.len) {
                        if (n.has_value != 0) {
                            n.value = value;
                            return false;
                        }
                        n.has_value = 1;
                        n.value = value;
                        n.subtree_count += 1;
                        for (path[0..path_len]) |anc| self.incSubtreeCount(anc);
                        self.total_len += 1;
                        return true;
                    }
                    const next_byte = key[pos];
                    if (n.findChild(next_byte)) |slot| {
                        path[path_len] = cur;
                        path_len += 1;
                        parent_byte = next_byte;
                        cur = n.children[slot];
                        pos += 1;
                        continue;
                    }
                    const leaf_ref = try self.allocLeaf(value, key[pos + 1 ..]);
                    errdefer {
                        const l = self.leaves.at(refIdx(leaf_ref));
                        self.freeNodeExtLabel(Leaf, l);
                        self.leaves.freeSlot(refIdx(leaf_ref));
                    }
                    const new_cur = try self.addChildAndInc(cur, next_byte, leaf_ref);
                    if (new_cur != cur) {
                        if (path_len == 0) {
                            rc[b0] = new_cur;
                        } else {
                            self.replaceChild(path[path_len - 1], parent_byte, new_cur);
                        }
                    }
                    for (path[0..path_len]) |anc| self.incSubtreeCount(anc);
                    self.total_len += 1;
                    return true;
                },
                .n48 => {
                    const n = self.n48s.at(refIdx(cur));
                    const rlen: usize = n.rest_len;
                    if (rlen != 0) {
                        const rest_ptr = self.nodeRestPtr(Node48, n);
                        const rem = key.len - pos;
                        const lcp = lcpLen(key.ptr + pos, rest_ptr, @min(rem, rlen));
                        if (lcp < rlen) {
                            return self.splitEdge(cur, rest_ptr[0..rlen], lcp, key, pos, value, rc, b0, path[0..path_len], parent_byte);
                        }
                        pos += rlen;
                    }
                    if (pos == key.len) {
                        if (n.has_value != 0) {
                            n.value = value;
                            return false;
                        }
                        n.has_value = 1;
                        n.value = value;
                        n.subtree_count += 1;
                        for (path[0..path_len]) |anc| self.incSubtreeCount(anc);
                        self.total_len += 1;
                        return true;
                    }
                    const next_byte = key[pos];
                    const slot = n.index[next_byte];
                    if (slot != 0xFF) {
                        path[path_len] = cur;
                        path_len += 1;
                        parent_byte = next_byte;
                        cur = n.children[slot];
                        pos += 1;
                        continue;
                    }
                    const leaf_ref = try self.allocLeaf(value, key[pos + 1 ..]);
                    errdefer {
                        const l = self.leaves.at(refIdx(leaf_ref));
                        self.freeNodeExtLabel(Leaf, l);
                        self.leaves.freeSlot(refIdx(leaf_ref));
                    }
                    const new_cur = try self.addChildAndInc(cur, next_byte, leaf_ref);
                    if (new_cur != cur) {
                        if (path_len == 0) {
                            rc[b0] = new_cur;
                        } else {
                            self.replaceChild(path[path_len - 1], parent_byte, new_cur);
                        }
                    }
                    for (path[0..path_len]) |anc| self.incSubtreeCount(anc);
                    self.total_len += 1;
                    return true;
                },
                .n256 => {
                    const n = self.n256s.at(refIdx(cur));
                    const rlen: usize = n.rest_len;
                    if (rlen != 0) {
                        const rest_ptr = self.nodeRestPtr(Node256, n);
                        const rem = key.len - pos;
                        const lcp = lcpLen(key.ptr + pos, rest_ptr, @min(rem, rlen));
                        if (lcp < rlen) {
                            return self.splitEdge(cur, rest_ptr[0..rlen], lcp, key, pos, value, rc, b0, path[0..path_len], parent_byte);
                        }
                        pos += rlen;
                    }
                    if (pos == key.len) {
                        if (n.has_value != 0) {
                            n.value = value;
                            return false;
                        }
                        n.has_value = 1;
                        n.value = value;
                        n.subtree_count += 1;
                        for (path[0..path_len]) |anc| self.incSubtreeCount(anc);
                        self.total_len += 1;
                        return true;
                    }
                    const next_byte = key[pos];
                    const ch = n.children[next_byte];
                    if (ch != NULL_REF) {
                        path[path_len] = cur;
                        path_len += 1;
                        parent_byte = next_byte;
                        cur = ch;
                        pos += 1;
                        continue;
                    }
                    const leaf_ref = try self.allocLeaf(value, key[pos + 1 ..]);
                    n.addChild(next_byte, leaf_ref);
                    n.subtree_count += 1;
                    for (path[0..path_len]) |anc| self.incSubtreeCount(anc);
                    self.total_len += 1;
                    return true;
                },
                else => unreachable,
            }
        }
    }

    pub fn remove(self: *RadixTree, key: []const u8) std.mem.Allocator.Error!bool {
        if (key.len == 0) {
            if (!self.root_has_value) return false;
            self.root_has_value = false;
            self.total_len -= 1;
            return true;
        }

        const rc = self.root_children orelse return false;
        const b0 = key[0];
        var cur = rc[b0];
        if (cur == NULL_REF) return false;

        var path: [256]RemoveStep = undefined;
        var path_len: usize = 0;
        var pos: usize = 1;

        while (true) {
            switch (refTag(cur)) {
                .leaf => {
                    const n = self.leaves.at(refIdx(cur));
                    const rlen: usize = n.rest_len;
                    if (key.len - pos != rlen) return false;
                    if (rlen != 0 and !eqlBytes(key.ptr + pos, self.nodeRestPtr(Leaf, n), rlen)) return false;
                    return self.deleteLeaf(cur, rc, b0, path[0..path_len]);
                },
                .n1 => {
                    const cur_idx = refIdx(cur);
                    const n = self.n1s.at(cur_idx);
                    const rlen: usize = n.rest_len;
                    if (rlen != 0) {
                        if (key.len - pos < rlen) return false;
                        if (!eqlBytes(key.ptr + pos, self.nodeRestPtr(Node1, n), rlen)) return false;
                        pos += rlen;
                    }
                    if (pos == key.len) {
                        if (n.has_value == 0) return false;
                        const child_ref = n.child;
                        const child_key = n.child_key;

                        var merged: [255]u8 = undefined;
                        const cur_rest = self.nodeRestPtr(Node1, n)[0..rlen];
                        const child_rest = self.getRestSlice(child_ref);
                        @memcpy(merged[0..rlen], cur_rest);
                        merged[rlen] = child_key;
                        @memcpy(merged[rlen + 1 .. rlen + 1 + child_rest.len], child_rest);
                        const merged_len = rlen + 1 + child_rest.len;

                        try self.replaceNodeLabel(child_ref, merged[0..merged_len]);

                        self.freeNodeExtLabel(Node1, self.n1s.at(cur_idx));
                        self.n1s.freeSlot(cur_idx);
                        if (path_len == 0) {
                            rc[b0] = child_ref;
                        } else {
                            self.replaceChild(path[path_len - 1].ref, path[path_len - 1].byte, child_ref);
                        }
                        for (path[0..path_len]) |s| self.decSubtreeCount(s.ref);
                        self.total_len -= 1;
                        return true;
                    }
                    const next_byte = key[pos];
                    if (next_byte != n.child_key) return false;
                    path[path_len] = .{ .ref = cur, .byte = next_byte };
                    path_len += 1;
                    cur = n.child;
                    pos += 1;
                },
                .n4 => {
                    const n = self.n4s.at(refIdx(cur));
                    const rlen: usize = n.rest_len;
                    if (rlen != 0) {
                        if (key.len - pos < rlen) return false;
                        if (!eqlBytes(key.ptr + pos, self.nodeRestPtr(Node4, n), rlen)) return false;
                        pos += rlen;
                    }
                    if (pos == key.len) {
                        if (n.has_value == 0) return false;
                        n.has_value = 0;
                        n.subtree_count -= 1;
                        for (path[0..path_len]) |s| self.decSubtreeCount(s.ref);
                        self.total_len -= 1;
                        return true;
                    }
                    const next_byte = key[pos];
                    const slot = n.findChild(next_byte) orelse return false;
                    path[path_len] = .{ .ref = cur, .byte = next_byte };
                    path_len += 1;
                    cur = n.children[slot];
                    pos += 1;
                },
                .n16 => {
                    const n = self.n16s.at(refIdx(cur));
                    const rlen: usize = n.rest_len;
                    if (rlen != 0) {
                        if (key.len - pos < rlen) return false;
                        if (!eqlBytes(key.ptr + pos, self.nodeRestPtr(Node16, n), rlen)) return false;
                        pos += rlen;
                    }
                    if (pos == key.len) {
                        if (n.has_value == 0) return false;
                        n.has_value = 0;
                        n.subtree_count -= 1;
                        for (path[0..path_len]) |s| self.decSubtreeCount(s.ref);
                        self.total_len -= 1;
                        return true;
                    }
                    const next_byte = key[pos];
                    const slot = n.findChild(next_byte) orelse return false;
                    path[path_len] = .{ .ref = cur, .byte = next_byte };
                    path_len += 1;
                    cur = n.children[slot];
                    pos += 1;
                },
                .n48 => {
                    const n = self.n48s.at(refIdx(cur));
                    const rlen: usize = n.rest_len;
                    if (rlen != 0) {
                        if (key.len - pos < rlen) return false;
                        if (!eqlBytes(key.ptr + pos, self.nodeRestPtr(Node48, n), rlen)) return false;
                        pos += rlen;
                    }
                    if (pos == key.len) {
                        if (n.has_value == 0) return false;
                        n.has_value = 0;
                        n.subtree_count -= 1;
                        for (path[0..path_len]) |s| self.decSubtreeCount(s.ref);
                        self.total_len -= 1;
                        return true;
                    }
                    const next_byte = key[pos];
                    const slot = n.index[next_byte];
                    if (slot == 0xFF) return false;
                    path[path_len] = .{ .ref = cur, .byte = next_byte };
                    path_len += 1;
                    cur = n.children[slot];
                    pos += 1;
                },
                .n256 => {
                    const n = self.n256s.at(refIdx(cur));
                    const rlen: usize = n.rest_len;
                    if (rlen != 0) {
                        if (key.len - pos < rlen) return false;
                        if (!eqlBytes(key.ptr + pos, self.nodeRestPtr(Node256, n), rlen)) return false;
                        pos += rlen;
                    }
                    if (pos == key.len) {
                        if (n.has_value == 0) return false;
                        n.has_value = 0;
                        n.subtree_count -= 1;
                        for (path[0..path_len]) |s| self.decSubtreeCount(s.ref);
                        self.total_len -= 1;
                        return true;
                    }
                    const next_byte = key[pos];
                    const ch = n.children[next_byte];
                    if (ch == NULL_REF) return false;
                    path[path_len] = .{ .ref = cur, .byte = next_byte };
                    path_len += 1;
                    cur = ch;
                    pos += 1;
                },
                else => unreachable,
            }
        }
    }

    pub fn nodeCount(self: *const RadixTree) usize {
        var total: usize = 1; // root
        const rc = self.root_children orelse return total;
        for (0..4) |wi| {
            var bm = self.root_bitmap[wi];
            while (bm != 0) {
                const bit: usize = @ctz(bm);
                bm &= bm - 1;
                total += self.countNodes(rc[(wi << 6) | bit]);
            }
        }
        return total;
    }

    fn countNodes(self: *const RadixTree, ref: NodeRef) usize {
        switch (refTag(ref)) {
            .leaf => return 1,
            .n1 => return 1 + self.countNodes(self.n1s.at(refIdx(ref)).child),
            .n4 => {
                const n = self.n4s.at(refIdx(ref));
                var total: usize = 1;
                for (0..n.num_children) |i| total += self.countNodes(n.children[i]);
                return total;
            },
            .n16 => {
                const n = self.n16s.at(refIdx(ref));
                var total: usize = 1;
                for (0..n.num_children) |i| total += self.countNodes(n.children[i]);
                return total;
            },
            .n48 => {
                const n = self.n48s.at(refIdx(ref));
                var total: usize = 1;
                for (0..4) |wi| {
                    var bm = n.bitmap[wi];
                    while (bm != 0) {
                        const bit: usize = @ctz(bm);
                        bm &= bm - 1;
                        total += self.countNodes(n.children[n.index[(wi << 6) | bit]]);
                    }
                }
                return total;
            },
            .n256 => {
                const n = self.n256s.at(refIdx(ref));
                var total: usize = 1;
                for (0..4) |wi| {
                    var bm = n.bitmap[wi];
                    while (bm != 0) {
                        const bit: usize = @ctz(bm);
                        bm &= bm - 1;
                        total += self.countNodes(n.children[(wi << 6) | bit]);
                    }
                }
                return total;
            },
            else => unreachable,
        }
    }

    pub fn height(self: *const RadixTree) usize {
        const rc = self.root_children orelse return 0;
        var max_h: usize = 0;
        for (0..4) |wi| {
            var bm = self.root_bitmap[wi];
            while (bm != 0) {
                const bit: usize = @ctz(bm);
                bm &= bm - 1;
                max_h = @max(max_h, 1 + self.nodeHeight(rc[(wi << 6) | bit]));
            }
        }
        return max_h;
    }

    fn nodeHeight(self: *const RadixTree, ref: NodeRef) usize {
        switch (refTag(ref)) {
            .leaf => return 0,
            .n1 => return 1 + self.nodeHeight(self.n1s.at(refIdx(ref)).child),
            .n4 => {
                const n = self.n4s.at(refIdx(ref));
                var max_h: usize = 0;
                for (0..n.num_children) |i| max_h = @max(max_h, 1 + self.nodeHeight(n.children[i]));
                return max_h;
            },
            .n16 => {
                const n = self.n16s.at(refIdx(ref));
                var max_h: usize = 0;
                for (0..n.num_children) |i| max_h = @max(max_h, 1 + self.nodeHeight(n.children[i]));
                return max_h;
            },
            .n48 => {
                const n = self.n48s.at(refIdx(ref));
                var max_h: usize = 0;
                for (0..4) |wi| {
                    var bm = n.bitmap[wi];
                    while (bm != 0) {
                        const bit: usize = @ctz(bm);
                        bm &= bm - 1;
                        max_h = @max(max_h, 1 + self.nodeHeight(n.children[n.index[(wi << 6) | bit]]));
                    }
                }
                return max_h;
            },
            .n256 => {
                const n = self.n256s.at(refIdx(ref));
                var max_h: usize = 0;
                for (0..4) |wi| {
                    var bm = n.bitmap[wi];
                    while (bm != 0) {
                        const bit: usize = @ctz(bm);
                        bm &= bm - 1;
                        max_h = @max(max_h, 1 + self.nodeHeight(n.children[(wi << 6) | bit]));
                    }
                }
                return max_h;
            },
            else => unreachable,
        }
    }
};
