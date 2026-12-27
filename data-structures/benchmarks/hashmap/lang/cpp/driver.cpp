// Hash map benchmark driver (C++). This is the canonical driver: the drivers
// for every other language are line-for-line ports of this file and must
// produce identical "checksum" and "verify" values for a correct hash map.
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

#include "hashmap.hpp"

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

static inline u64 now_ns() {
    return (u64)std::chrono::duration_cast<std::chrono::nanoseconds>(
               std::chrono::steady_clock::now().time_since_epoch())
        .count();
}

[[noreturn]] static void fail(const char* case_name, u64 n, const std::string& msg) {
    std::fprintf(stderr, "FAIL %s n=%llu: %s\n", case_name, (unsigned long long)n, msg.c_str());
    std::exit(1);
}

// The smallest capacity (a power of two, at least 16) whose load factor stays
// at or below 7/8 with `entries` entries.
static u64 min_capacity(u64 entries) {
    u64 c = 16;
    while (entries * 8 > c * 7) c *= 2;
    return c;
}

// capacity() must be a power of two of at least 16, must respect the maximum
// load factor of 7/8, and must not exceed twice the smallest capacity that
// fits `max_keys` entries, where `max_keys` is an upper bound on the number
// of entries the map can ever have held in this case.
static void check_capacity(const char* case_name, u64 n, u64 len, u64 cap, u64 max_keys) {
    if (cap < 16 || (cap & (cap - 1)) != 0) {
        fail(case_name, n,
             "capacity() = " + std::to_string(cap) + " is not a power of two of at least 16");
    }
    if (len * 8 > cap * 7) {
        fail(case_name, n,
             "load factor above 7/8: len() = " + std::to_string(len) + " with capacity() = " +
                 std::to_string(cap));
    }
    u64 limit = 2 * min_capacity(max_keys);
    if (cap > limit) {
        fail(case_name, n,
             "capacity() = " + std::to_string(cap) + " but a map that has held at most " +
                 std::to_string(max_keys) + " entries may have a capacity of at most " +
                 std::to_string(limit));
    }
}

static const i64 EDGE_KEYS[5] = {0, -1, 1, I64_MIN, I64_MAX};

// Hash the observable state of the map: its length, a full scan (hashed
// independently of the order the entries come in), some point lookups, and
// the behaviour of a few special keys. The map is left as it was found.
static u64 verify_full(const char* case_name, u64 n, HashMap& m, u64 max_keys) {
    u64 h = FOLD_INIT;
    u64 len = (u64)m.len();
    fold(h, len);
    check_capacity(case_name, n, len, (u64)m.capacity(), max_keys);

    std::vector<i64> bk(len + 1), bv(len + 1);
    u64 c = (u64)m.scan(bk.data(), bv.data());
    fold(h, c);
    u64 sum = 0, xr = 0;
    for (u64 i = 0; i < c; i++) {
        u64 e = mix64((u64)bk[i] ^ mix64((u64)bv[i]));
        sum += e;
        xr ^= e;
    }
    fold(h, sum);
    fold(h, xr);

    for (u64 j = 0; j < 64; j++) {
        i64 k = key_at(rnd(101, j) % (2 * n));
        std::optional<i64> v = m.get(k);
        fold(h, v ? 1 : 0);
        fold(h, v ? (u64)*v : 0);
    }

    for (u64 j = 0; j < 5; j++) {
        i64 k = EDGE_KEYS[j];
        std::optional<i64> v = m.get(k);
        fold(h, v ? 1 : 0);
        fold(h, v ? (u64)*v : 0);
        if (v) continue;  // already an entry: leave it alone
        fold(h, m.insert(k, 7) ? 1 : 0);  // new key
        v = m.get(k);
        fold(h, v ? (u64)*v : 0);
        fold(h, m.insert(k, 9) ? 1 : 0);  // replaces the value
        v = m.get(k);
        fold(h, v ? (u64)*v : 0);
        fold(h, (u64)m.len());
        fold(h, m.remove(k) ? 1 : 0);
        fold(h, m.remove(k) ? 1 : 0);  // already removed
        v = m.get(k);
        fold(h, v ? 1 : 0);
    }
    fold(h, (u64)m.len());
    return h;
}

// Insert key_at(0..count) with their initial values (untimed setup).
static void fill(HashMap& m, u64 count) {
    for (u64 i = 0; i < count; i++) {
        i64 k = key_at(i);
        m.insert(k, val_of(k));
    }
}

struct Result {
    u64 ops, ns, checksum, verify;
};

// ------------------------------------------------------------------ cases

// insert: 2 rounds of n inserts of new keys into an empty map, growing it
// from 16 slots. Each round builds a new map; the previous one is destroyed
// outside the timed region.
static Result case_insert(const char* name, u64 n) {
    const u64 rounds = 2;
    std::vector<i64> ks(n), vs(n);
    for (u64 i = 0; i < n; i++) {
        ks[i] = key_at(i);
        vs[i] = val_of(ks[i]);
    }
    u64 acc = 0, ns = 0, h = FOLD_INIT;
    for (u64 round = 0; round < rounds; round++) {
        HashMap m;
        u64 t0 = now_ns();
        for (u64 i = 0; i < n; i++) {
            acc += m.insert(ks[i], vs[i]) ? 1 : 0;
        }
        ns += now_ns() - t0;
        fold(h, (u64)m.len());
        fold(h, (u64)m.capacity());
        if (round + 1 == rounds) fold(h, verify_full(name, n, m, n));
    }
    return {rounds * n, ns, acc, h};
}

// update: 6 passes of n inserts that each replace the value of a key that is
// already present.
static Result case_update(const char* name, u64 n) {
    const u64 passes = 6;
    HashMap m;
    fill(m, n);
    std::vector<i64> ks(n), vs(n);
    for (u64 j = 0; j < n; j++) {
        u64 r = rnd(2, j);
        ks[j] = key_at(r % n);
        vs[j] = (i64)(mix64(r) | 1);
    }
    u64 acc = 0;
    u64 t0 = now_ns();
    for (u64 pass = 0; pass < passes; pass++) {
        for (u64 j = 0; j < n; j++) {
            acc += m.insert(ks[j], vs[j]) ? 1 : 0;
        }
    }
    u64 ns = now_ns() - t0;
    return {passes * n, ns, acc, verify_full(name, n, m, n)};
}

// get_hit:  8 passes of n lookups of keys that are present, in random order.
// get_miss: 4 passes of n lookups of keys that are absent.
static Result case_get(const char* name, u64 n, bool hit) {
    const u64 passes = hit ? 8 : 4;
    HashMap m;
    fill(m, n);
    std::vector<i64> q(n);
    for (u64 j = 0; j < n; j++) {
        q[j] = hit ? key_at(rnd(3, j) % n) : key_at(n + j);
    }
    u64 acc = 0;
    u64 t0 = now_ns();
    for (u64 pass = 0; pass < passes; pass++) {
        for (u64 j = 0; j < n; j++) {
            if (std::optional<i64> v = m.get(q[j])) {
                acc += (u64)*v + 1;
            }
        }
    }
    u64 ns = now_ns() - t0;
    return {passes * n, ns, acc, verify_full(name, n, m, n)};
}

// get_dense: n lookups, half of present and half of absent keys, on a map
// filled to just under the maximum load factor for its capacity.
static Result case_get_dense(const char* name, u64 n) {
    u64 count = min_capacity(n) * 7 / 8 - 2;
    HashMap m;
    fill(m, count);
    std::vector<i64> q(n);
    for (u64 j = 0; j < n; j++) {
        u64 r = rnd(7, j);
        q[j] = (r & 1) ? key_at((r >> 8) % count) : key_at(count + j);
    }
    u64 acc = 0;
    u64 t0 = now_ns();
    for (u64 j = 0; j < n; j++) {
        if (std::optional<i64> v = m.get(q[j])) {
            acc += (u64)*v + 1;
        }
    }
    u64 ns = now_ns() - t0;
    return {n, ns, acc, verify_full(name, n, m, count)};
}

// scan: 80 full scans of a map of n entries.
static Result case_scan(const char* name, u64 n) {
    HashMap m;
    fill(m, n);
    const u64 scans = 80;
    std::vector<i64> bk(n), bv(n);
    u64 acc = 0;
    u64 t0 = now_ns();
    for (u64 s = 0; s < scans; s++) {
        u64 c = (u64)m.scan(bk.data(), bv.data());
        acc += c;
        for (u64 x = 0; x < c; x++) {
            acc += (u64)bk[x] + (u64)bv[x];
        }
    }
    u64 ns = now_ns() - t0;
    return {scans, ns, acc, verify_full(name, n, m, n)};
}

// delete_half: 4 rounds that each remove half of the keys of a map of n keys.
// Between rounds the removed keys are inserted again (untimed).
static Result case_delete_half(const char* name, u64 n) {
    const u64 rounds = 4;
    HashMap m;
    fill(m, n);
    u64 count = n / 2;
    std::vector<i64> d(count), dv(count);
    for (u64 j = 0; j < count; j++) {
        d[j] = key_at(2 * j + 1);
        dv[j] = val_of(d[j]);
    }
    u64 acc = 0, ns = 0;
    for (u64 round = 0; round < rounds; round++) {
        if (round > 0) {  // put the removed keys back (untimed)
            for (u64 j = 0; j < count; j++) m.insert(d[j], dv[j]);
        }
        u64 t0 = now_ns();
        for (u64 j = 0; j < count; j++) {
            acc += m.remove(d[j]) ? 1 : 0;
        }
        ns += now_ns() - t0;
    }

    u64 h = verify_full(name, n, m, n);
    for (u64 i = 0; i < n; i++) {  // removed keys are gone, the rest remain
        std::optional<i64> v = m.get(key_at(i));
        fold(h, v ? 1 : 0);
        fold(h, v ? (u64)*v : 0);
    }
    for (u64 j = 0; j < 16; j++) {  // removing keys that were never present
        fold(h, m.remove(key_at(n + j)) ? 1 : 0);
    }
    if (n >= 2) fold(h, m.remove(key_at(1)) ? 1 : 0);  // already removed
    fold(h, (u64)m.len());
    return {rounds * count, ns, acc, h};
}

// delete_all: 3 rounds that each remove every key of a map of n keys, in an
// order unrelated to the order of insertion, leaving an empty map that must
// still be usable. The map is filled before each round (untimed): the first
// time from new, after that by refilling the emptied map.
static Result case_delete_all(const char* name, u64 n) {
    const u64 rounds = 3;
    HashMap m;
    std::vector<i64> ks(n), vs(n), d(n);
    for (u64 i = 0; i < n; i++) {
        ks[i] = key_at(i);
        vs[i] = val_of(ks[i]);
    }
    for (u64 j = 0; j < n; j++) d[j] = ks[(j * 1000000007ULL) % n];
    u64 acc = 0, ns = 0;
    for (u64 round = 0; round < rounds; round++) {
        for (u64 i = 0; i < n; i++) m.insert(ks[i], vs[i]);  // (re)fill, untimed
        u64 t0 = now_ns();
        for (u64 j = 0; j < n; j++) {
            acc += m.remove(d[j]) ? 1 : 0;
        }
        ns += now_ns() - t0;
    }

    u64 h = verify_full(name, n, m, n);
    u64 again = std::min<u64>(n, 100);  // an emptied map must be usable again
    for (u64 i = 0; i < again; i++) {
        i64 k = key_at(i);
        fold(h, m.insert(k, val_of(k)) ? 1 : 0);
    }
    fold(h, verify_full(name, n, m, n));
    return {rounds * n, ns, acc, h};
}

enum : u8 { OP_GET = 0, OP_INSERT = 1, OP_REMOVE = 2 };

// Run a precomputed operation stream; shared by `mixed` and `churn`.
static inline u64 run_ops(HashMap& m, const std::vector<u8>& op, const std::vector<i64>& a,
                          const std::vector<i64>& b) {
    u64 acc = 0;
    u64 n = op.size();
    for (u64 j = 0; j < n; j++) {
        switch (op[j]) {
            case OP_GET:
                if (std::optional<i64> v = m.get(a[j])) acc += (u64)*v + 1;
                break;
            case OP_INSERT:
                acc += m.insert(a[j], b[j]) ? 1 : 0;
                break;
            default:
                acc += m.remove(a[j]) ? 1 : 0;
        }
    }
    return acc;
}

// mixed: 4 passes over a stream of n operations on a map of n keys: 70% get,
// 15% insert, 15% remove. Keys are drawn from a domain of 2n keys, half of
// which start out present. Each pass starts from the map the previous one
// left behind.
static Result case_mixed(const char* name, u64 n) {
    const u64 passes = 4;
    HashMap m;
    fill(m, n);
    std::vector<u8> op(n);
    std::vector<i64> a(n), b(n);
    for (u64 j = 0; j < n; j++) {
        u64 r = rnd(9, j);
        u64 p = r % 100;
        a[j] = key_at((r >> 8) % (2 * n));
        if (p < 70) {
            op[j] = OP_GET;
            b[j] = 0;
        } else if (p < 85) {
            op[j] = OP_INSERT;
            b[j] = (i64)(mix64(r) | 1);
        } else {
            op[j] = OP_REMOVE;
            b[j] = 0;
        }
    }
    u64 acc = 0;
    u64 t0 = now_ns();
    for (u64 pass = 0; pass < passes; pass++) {
        acc += run_ops(m, op, a, b);
    }
    u64 ns = now_ns() - t0;
    return {passes * n, ns, acc, verify_full(name, n, m, 2 * n)};
}

// churn: 2 passes over a stream of 2n write-heavy operations on an initially
// empty map, over a domain of n/4 keys. The stream alternates between growing
// phases (75% insert, 5% remove) and shrinking phases (5% insert, 75% remove);
// the rest is get. The second pass starts from the map the first left behind.
static Result case_churn(const char* name, u64 n) {
    const u64 passes = 2;
    HashMap m;
    u64 domain = std::max<u64>(1, n / 4);
    u64 count = 2 * n;
    std::vector<u8> op(count);
    std::vector<i64> a(count), b(count);
    for (u64 j = 0; j < count; j++) {
        u64 r = rnd(10, j);
        u64 p = r % 100;
        bool grow = ((j * 8 / count) % 2) == 0;
        u64 insert_below = grow ? 75 : 5;
        a[j] = key_at((r >> 8) % domain);
        if (p < insert_below) {
            op[j] = OP_INSERT;
            b[j] = (i64)(mix64(r) | 1);
        } else if (p < 80) {
            op[j] = OP_REMOVE;
            b[j] = 0;
        } else {
            op[j] = OP_GET;
            b[j] = 0;
        }
    }
    u64 acc = 0;
    u64 t0 = now_ns();
    for (u64 pass = 0; pass < passes; pass++) {
        acc += run_ops(m, op, a, b);
    }
    u64 ns = now_ns() - t0;
    return {passes * count, ns, acc, verify_full(name, n, m, domain)};
}

// ------------------------------------------------------------------- main

static const char* CASES[] = {
    "insert", "update", "get_hit",     "get_miss",   "get_dense",
    "scan",   "delete_half", "delete_all", "mixed", "churn",
};

static Result run_case(const char* name, u64 n) {
    std::string c = name;
    if (c == "insert") return case_insert(name, n);
    if (c == "update") return case_update(name, n);
    if (c == "get_hit") return case_get(name, n, true);
    if (c == "get_miss") return case_get(name, n, false);
    if (c == "get_dense") return case_get_dense(name, n);
    if (c == "scan") return case_scan(name, n);
    if (c == "delete_half") return case_delete_half(name, n);
    if (c == "delete_all") return case_delete_all(name, n);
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
