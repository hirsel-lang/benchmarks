// Red-black tree benchmark driver (C++). This is the canonical driver: the
// drivers for every other language are line-for-line ports of this file and
// must produce identical "checksum" and "verify" values for a correct
// red-black tree.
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
//                      into "checksum" (wrapping u64 arithmetic). A few
//                      cases run it in several rounds and add the times up;
//                      the work between rounds (refilling the tree) is untimed
//   verify  (untimed)  inspect the tree; results are hashed into "verify"

#include "rbtree.hpp"

#include <algorithm>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <limits>
#include <optional>
#include <string>
#include <vector>

using u64 = std::uint64_t;
using i64 = std::int64_t;
using u8 = std::uint8_t;

static const i64 I64_MIN = std::numeric_limits<i64>::min();
static const i64 I64_MAX = std::numeric_limits<i64>::max();

// ---------------------------------------------------------------- helpers

// splitmix64 finalizer: a bijection on 64-bit integers.
static inline u64 mix64(u64 x) {
    x += 0x9E3779B97F4A7C15ULL;
    x = (x ^ (x >> 30)) * 0xBF58476D1CE4E5B9ULL;
    x = (x ^ (x >> 27)) * 0x94D049BB133111EBULL;
    return x ^ (x >> 31);
}

// The i-th workload key. Distinct i give distinct keys.
static inline i64 key_at(u64 i) { return (i64)mix64(i); }

// The value first stored for a key. Always odd, so never INT64_MIN.
static inline i64 val_of(i64 k) {
    return (i64)(mix64((u64)k ^ 0xA5A5A5A5A5A5A5A5ULL) | 1);
}

// The j-th pseudo-random number of stream `salt`.
static inline u64 rnd(u64 salt, u64 j) { return mix64(mix64(salt) + j); }

// Order-sensitive hash step (FNV-1a over 64-bit words).
static const u64 FOLD_INIT = 0xCBF29CE484222325ULL;
static inline void fold(u64& h, u64 x) { h = (h ^ x) * 0x100000001B3ULL; }

static inline i64 sat_add(i64 a, i64 span) {
    return a > I64_MAX - span ? I64_MAX : a + span;
}

static inline u64 now_ns() {
    return (u64)std::chrono::duration_cast<std::chrono::nanoseconds>(
               std::chrono::steady_clock::now().time_since_epoch())
        .count();
}

[[noreturn]] static void fail(const char* case_name, u64 n, const std::string& msg) {
    std::fprintf(stderr, "FAIL %s n=%llu: %s\n", case_name, (unsigned long long)n, msg.c_str());
    std::exit(1);
}

// A red-black tree holding `len` keys has a bounded number of levels: at least
// as many as a perfectly balanced binary tree, and at most twice its largest
// possible black-height, 2 * floor(log2(len + 1)). Anything outside the
// bounds is not a valid red-black tree.
static void check_height(const char* case_name, u64 n, u64 len, u64 height) {
    u64 lo = 0, hi = 0;
    if (len > 0) {
        lo = 1;
        u64 cap = 1;  // max keys in a tree of `lo` levels
        while (cap < len) {
            lo++;
            cap = cap * 2 + 1;
        }
        hi = 1;
        u64 need = 3;  // min keys in a tree of black-height `hi + 1`
        while (need <= len) {
            hi++;
            need = need * 2 + 1;
        }
        hi *= 2;
    }
    if (height < lo || height > hi) {
        fail(case_name, n,
             "height() = " + std::to_string(height) + " but a red-black tree with " +
                 std::to_string(len) + " keys must have between " + std::to_string(lo) +
                 " and " + std::to_string(hi) + " levels");
    }
}

// Hash the observable state of the tree: its length, a full in-order scan,
// some point lookups, and some range queries with arbitrary bounds.
static u64 verify_full(const char* case_name, u64 n, const RBTree& t) {
    u64 h = FOLD_INIT;
    u64 len = (u64)t.len();
    fold(h, len);
    check_height(case_name, n, len, (u64)t.height());

    std::vector<i64> bk(len + 1), bv(len + 1);
    u64 c = (u64)t.range(I64_MIN, I64_MAX, bk.data(), bv.data(), len + 1);
    fold(h, c);
    for (u64 i = 0; i < c; i++) {
        fold(h, (u64)bk[i]);
        fold(h, (u64)bv[i]);
    }

    for (u64 j = 0; j < 64; j++) {
        i64 k = key_at(rnd(101, j) % (2 * n));
        std::optional<i64> v = t.get(k);
        fold(h, v ? 1 : 0);
        fold(h, v ? (u64)*v : 0);
    }

    i64 pk[8], pv[8];
    i64 span = (I64_MAX / (i64)(len + 64)) * 16;
    for (u64 j = 0; j < 32; j++) {
        i64 lo = (i64)rnd(102, j);
        i64 hi = sat_add(lo, span);
        c = (u64)t.range(lo, hi, pk, pv, 8);
        fold(h, c);
        for (u64 i = 0; i < c; i++) {
            fold(h, (u64)pk[i]);
            fold(h, (u64)pv[i]);
        }
    }

    c = (u64)t.range(-5, 5, pk, pv, 8);
    fold(h, c);
    for (u64 i = 0; i < c; i++) {
        fold(h, (u64)pk[i]);
        fold(h, (u64)pv[i]);
    }
    fold(h, (u64)t.range(5, 4, pk, pv, 8));              // lo > hi
    fold(h, (u64)t.range(I64_MIN, I64_MAX, pk, pv, 0));  // limit 0
    return h;
}

// Insert key_at(0..n) with their initial values (untimed setup).
static void fill(RBTree& t, u64 n) {
    for (u64 i = 0; i < n; i++) {
        i64 k = key_at(i);
        t.insert(k, val_of(k));
    }
}

struct Result {
    u64 ops, ns, checksum, verify;
};

// ------------------------------------------------------------------ cases

// insert_sequential: 4 rounds of n inserts of ascending keys into an empty tree.
// insert_random:     n inserts of random keys into an empty tree.
// Each round builds a new tree; the previous one is destroyed outside the
// timed region.
static Result case_insert(const char* name, u64 n, bool sequential) {
    const u64 rounds = sequential ? 4 : 1;
    std::vector<i64> ks(n), vs(n);
    for (u64 i = 0; i < n; i++) {
        ks[i] = sequential ? (i64)i - (i64)(n / 2) : key_at(i);
        vs[i] = val_of(ks[i]);
    }
    u64 acc = 0, ns = 0, h = FOLD_INIT;
    for (u64 round = 0; round < rounds; round++) {
        RBTree t;
        u64 t0 = now_ns();
        for (u64 i = 0; i < n; i++) {
            acc += t.insert(ks[i], vs[i]) ? 1 : 0;
        }
        ns += now_ns() - t0;
        fold(h, (u64)t.len());
        if (round + 1 == rounds) fold(h, verify_full(name, n, t));
    }
    return {rounds * n, ns, acc, h};
}

// get_hit:  2 passes of n lookups of keys that are present, in random order.
// get_miss: 2 passes of n lookups of keys that are absent.
static Result case_get(const char* name, u64 n, bool hit) {
    const u64 passes = 2;
    RBTree t;
    fill(t, n);
    std::vector<i64> q(n);
    for (u64 j = 0; j < n; j++) {
        q[j] = hit ? key_at(rnd(3, j) % n) : key_at(n + j);
    }
    u64 acc = 0;
    u64 t0 = now_ns();
    for (u64 pass = 0; pass < passes; pass++) {
        for (u64 j = 0; j < n; j++) {
            if (std::optional<i64> v = t.get(q[j])) {
                acc += (u64)*v + 1;
            }
        }
    }
    u64 ns = now_ns() - t0;
    return {passes * n, ns, acc, verify_full(name, n, t)};
}

// range_short: n/8 range queries that each return 100 entries.
// range_long:  200 range queries that each return n/10 entries.
static Result case_range(const char* name, u64 n, bool is_short) {
    RBTree t;
    fill(t, n);
    std::vector<i64> sorted(n);
    for (u64 i = 0; i < n; i++) sorted[i] = key_at(i);
    std::sort(sorted.begin(), sorted.end());

    u64 span = is_short ? std::min<u64>(100, n) : std::max<u64>(1, n / 10);
    u64 q = is_short ? std::max<u64>(1, n / 8) : 200;
    u64 limit = is_short ? 128 : span;
    std::vector<i64> lo(q), hi(q);
    for (u64 j = 0; j < q; j++) {
        u64 start = rnd(is_short ? 5 : 6, j) % (n - span + 1);
        lo[j] = sorted[start];
        hi[j] = sorted[start + span - 1];
    }
    std::vector<i64> bk(limit), bv(limit);
    u64 acc = 0;
    u64 t0 = now_ns();
    for (u64 j = 0; j < q; j++) {
        u64 c = (u64)t.range(lo[j], hi[j], bk.data(), bv.data(), limit);
        acc += c;
        for (u64 x = 0; x < c; x++) {
            acc += (u64)bk[x] + (u64)bv[x];
        }
    }
    u64 ns = now_ns() - t0;
    return {q, ns, acc, verify_full(name, n, t)};
}

// delete_random: 2 rounds that each remove half of the keys of a tree of n
// keys, in random order. Between rounds the removed keys are inserted again
// (untimed).
static Result case_delete_random(const char* name, u64 n) {
    const u64 rounds = 2;
    RBTree t;
    fill(t, n);
    u64 m = n / 2;
    std::vector<i64> d(m), dv(m);
    for (u64 j = 0; j < m; j++) {
        d[j] = key_at(2 * j + 1);
        dv[j] = val_of(d[j]);
    }
    u64 acc = 0, ns = 0;
    for (u64 round = 0; round < rounds; round++) {
        if (round > 0) {  // put the removed keys back (untimed)
            for (u64 j = 0; j < m; j++) t.insert(d[j], dv[j]);
        }
        u64 t0 = now_ns();
        for (u64 j = 0; j < m; j++) {
            acc += t.remove(d[j]) ? 1 : 0;
        }
        ns += now_ns() - t0;
    }

    u64 h = verify_full(name, n, t);
    for (u64 i = 0; i < n; i++) {  // removed keys are gone, the rest remain
        std::optional<i64> v = t.get(key_at(i));
        fold(h, v ? 1 : 0);
        fold(h, v ? (u64)*v : 0);
    }
    for (u64 j = 0; j < 16; j++) {  // removing keys that were never present
        fold(h, t.remove(key_at(n + j)) ? 1 : 0);
    }
    if (n >= 2) fold(h, t.remove(key_at(1)) ? 1 : 0);  // already removed
    fold(h, (u64)t.len());
    return {rounds * m, ns, acc, h};
}

// delete_sequential: 5 rounds that each remove every key of a tree of n keys
// in ascending order, leaving an empty tree. The tree is filled before each
// round (untimed): the first time from new, after that by refilling the
// emptied tree, always in the same random order.
static Result case_delete_sequential(const char* name, u64 n) {
    const u64 rounds = 5;
    RBTree t;
    std::vector<i64> ks(n), vs(n), sorted(n);
    for (u64 i = 0; i < n; i++) {
        ks[i] = key_at(i);
        vs[i] = val_of(ks[i]);
        sorted[i] = ks[i];
    }
    std::sort(sorted.begin(), sorted.end());
    u64 acc = 0, ns = 0;
    for (u64 round = 0; round < rounds; round++) {
        for (u64 i = 0; i < n; i++) t.insert(ks[i], vs[i]);  // (re)fill, untimed
        u64 t0 = now_ns();
        for (u64 i = 0; i < n; i++) {
            acc += t.remove(sorted[i]) ? 1 : 0;
        }
        ns += now_ns() - t0;
    }

    u64 h = verify_full(name, n, t);
    u64 m = std::min<u64>(n, 100);  // an emptied tree must be usable again
    for (u64 i = 0; i < m; i++) {
        i64 k = key_at(i);
        fold(h, t.insert(k, val_of(k)) ? 1 : 0);
    }
    fold(h, verify_full(name, n, t));
    return {rounds * n, ns, acc, h};
}

enum : u8 { OP_GET = 0, OP_INSERT = 1, OP_REMOVE = 2, OP_RANGE = 3 };

// Run a precomputed operation stream; shared by `mixed` and `churn`.
static inline u64 run_ops(RBTree& t, const std::vector<u8>& op, const std::vector<i64>& a,
                          const std::vector<i64>& b, i64* bk, i64* bv, u64 limit) {
    u64 acc = 0;
    u64 n = op.size();
    for (u64 j = 0; j < n; j++) {
        switch (op[j]) {
            case OP_GET:
                if (std::optional<i64> v = t.get(a[j])) acc += (u64)*v + 1;
                break;
            case OP_INSERT:
                acc += t.insert(a[j], b[j]) ? 1 : 0;
                break;
            case OP_REMOVE:
                acc += t.remove(a[j]) ? 1 : 0;
                break;
            default: {
                u64 c = (u64)t.range(a[j], b[j], bk, bv, limit);
                acc += c;
                for (u64 x = 0; x < c; x++) acc += (u64)bk[x] + (u64)bv[x];
            }
        }
    }
    return acc;
}

// mixed: n operations on a tree of n keys: 70% get, 12% insert, 12% remove,
// 6% range (about 32 entries each). Keys are drawn from a domain of 2n keys,
// half of which start out present.
static Result case_mixed(const char* name, u64 n) {
    RBTree t;
    fill(t, n);
    std::vector<u8> op(n);
    std::vector<i64> a(n), b(n);
    i64 span = (I64_MAX / (i64)(n + 64)) * 64;
    for (u64 j = 0; j < n; j++) {
        u64 r = rnd(9, j);
        u64 p = r % 100;
        i64 k = key_at((r >> 8) % (2 * n));
        a[j] = k;
        if (p < 70) {
            op[j] = OP_GET;
            b[j] = 0;
        } else if (p < 82) {
            op[j] = OP_INSERT;
            b[j] = (i64)(mix64(r) | 1);
        } else if (p < 94) {
            op[j] = OP_REMOVE;
            b[j] = 0;
        } else {
            op[j] = OP_RANGE;
            b[j] = sat_add(k, span);
        }
    }
    i64 bk[64], bv[64];
    u64 t0 = now_ns();
    u64 acc = run_ops(t, op, a, b, bk, bv, 64);
    u64 ns = now_ns() - t0;
    return {n, ns, acc, verify_full(name, n, t)};
}

// churn: 3 passes over a stream of n write-heavy operations on an initially
// empty tree, over a domain of n/16 keys. The stream alternates between
// growing phases (75% insert, 5% remove) and shrinking phases (5% insert,
// 75% remove); the rest is 15% get and 5% range. Each pass starts from the
// tree the previous one left behind.
static Result case_churn(const char* name, u64 n) {
    const u64 passes = 3;
    RBTree t;
    u64 domain = std::max<u64>(1, n / 16);
    std::vector<u8> op(n);
    std::vector<i64> a(n), b(n);
    i64 span = (I64_MAX / (i64)(domain + 64)) * 16;
    for (u64 j = 0; j < n; j++) {
        u64 r = rnd(10, j);
        u64 p = r % 100;
        i64 k = key_at((r >> 8) % domain);
        bool grow = ((j * 8 / n) % 2) == 0;
        u64 insert_below = grow ? 75 : 5;
        a[j] = k;
        if (p < insert_below) {
            op[j] = OP_INSERT;
            b[j] = (i64)(mix64(r) | 1);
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
    i64 bk[64], bv[64];
    u64 acc = 0;
    u64 t0 = now_ns();
    for (u64 pass = 0; pass < passes; pass++) {
        acc += run_ops(t, op, a, b, bk, bv, 64);
    }
    u64 ns = now_ns() - t0;
    return {passes * n, ns, acc, verify_full(name, n, t)};
}

// ------------------------------------------------------------------- main

static const char* CASES[] = {
    "insert_sequential", "insert_random", "get_hit",           "get_miss", "range_short",
    "range_long",        "delete_random", "delete_sequential", "mixed",    "churn",
};

static Result run_case(const char* name, u64 n) {
    std::string c = name;
    if (c == "insert_sequential") return case_insert(name, n, true);
    if (c == "insert_random") return case_insert(name, n, false);
    if (c == "get_hit") return case_get(name, n, true);
    if (c == "get_miss") return case_get(name, n, false);
    if (c == "range_short") return case_range(name, n, true);
    if (c == "range_long") return case_range(name, n, false);
    if (c == "delete_random") return case_delete_random(name, n);
    if (c == "delete_sequential") return case_delete_sequential(name, n);
    if (c == "mixed") return case_mixed(name, n);
    if (c == "churn") return case_churn(name, n);
    std::fprintf(stderr, "unknown case: %s\n", name);
    std::exit(2);
}

int main(int argc, char** argv) {
    if (argc != 5) {
        std::fprintf(stderr, "usage: %s <case|all> <n> <reps> <warmup>\n", argv[0]);
        return 2;
    }
    std::string which = argv[1];
    u64 n = std::strtoull(argv[2], nullptr, 10);
    u64 reps = std::strtoull(argv[3], nullptr, 10);
    u64 warmup = std::strtoull(argv[4], nullptr, 10);
    if (n < 1) {
        std::fprintf(stderr, "n must be at least 1\n");
        return 2;
    }
    for (const char* name : CASES) {
        if (which != "all" && which != name) continue;
        for (u64 rep = 0; rep < warmup + reps; rep++) {
            Result r = run_case(name, n);
            std::printf(
                "{\"case\":\"%s\",\"n\":%llu,\"rep\":%llu,\"warmup\":%s,\"ops\":%llu,"
                "\"ns\":%llu,\"checksum\":\"%llu\",\"verify\":\"%llu\"}\n",
                name, (unsigned long long)n, (unsigned long long)rep,
                rep < warmup ? "true" : "false", (unsigned long long)r.ops,
                (unsigned long long)r.ns, (unsigned long long)r.checksum,
                (unsigned long long)r.verify);
            std::fflush(stdout);
        }
    }
    return 0;
}
