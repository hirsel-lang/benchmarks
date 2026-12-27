// Binary heap benchmark driver (C++). This is the canonical driver: the
// drivers for every other language are line-for-line ports of this file and
// must produce identical "checksum" and "verify" values for a correct heap.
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

#include "heap.hpp"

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

// The value that goes with a key.
static inline i64 val_of(i64 k) {
    return (i64)(mix64((u64)k ^ 0xA5A5A5A5A5A5A5A5ULL) | 1);
}

// The j-th pseudo-random number of stream `salt`.
static inline u64 rnd(u64 salt, u64 j) { return mix64(mix64(salt) + j); }

// Order-sensitive hash step (FNV-1a over 64-bit words).
static const u64 FOLD_INIT = 0xCBF29CE484222325ULL;
static inline void fold(u64& h, u64 x) { h = (h ^ x) * 0x100000001B3ULL; }

// Combine the j-th entry a timed loop received into its checksum. The sum
// depends on which entry arrived at which step, and has no dependency chain.
static inline void take(u64& acc, u64 j, i64 key, i64 value) {
    acc += ((u64)key ^ j) + ((u64)value ^ (j << 32));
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

static inline bool entry_less(i64 ak, i64 av, i64 bk, i64 bv) {
    return ak < bk || (ak == bk && av < bv);
}

// Entries pushed during verification: extreme keys and values, equal keys
// with different values, and one entry twice.
static const i64 EDGE[8][2] = {
    {I64_MIN, 5}, {I64_MAX, 0}, {I64_MIN, -5},      {0, 0},
    {I64_MIN, -5}, {-1, I64_MIN}, {I64_MAX, I64_MAX}, {I64_MIN, I64_MIN},
};

// Hash the observable state of the heap. Checks the heap property at every
// position through slot(), hashes the contents independently of their
// layout, then pushes a few special entries and pops the smallest entries.
// The heap is modified: this is the last thing a case does with it.
static u64 verify_full(const char* case_name, u64 n, Heap& hp) {
    u64 h = FOLD_INIT;
    u64 len = (u64)hp.len();
    fold(h, len);

    std::vector<i64> bk(len), bv(len);
    for (u64 i = 0; i < len; i++) {
        Entry e = hp.slot(i);
        bk[i] = e.key;
        bv[i] = e.value;
    }
    u64 sum = 0, xr = 0;
    for (u64 i = 0; i < len; i++) {
        if (i > 0) {
            u64 p = (i - 1) / 2;
            if (entry_less(bk[i], bv[i], bk[p], bv[p])) {
                fail(case_name, n,
                     "heap property violated: slot(" + std::to_string(i) +
                         ") is smaller than its parent slot(" + std::to_string(p) + ")");
            }
        }
        u64 e = mix64((u64)bk[i] ^ mix64((u64)bv[i]));
        sum += e;
        xr ^= e;
    }
    fold(h, sum);
    fold(h, xr);

    std::optional<Entry> t = hp.peek();
    fold(h, t ? 1 : 0);
    if (t) {
        fold(h, (u64)t->key);
        fold(h, (u64)t->value);
    }

    for (u64 j = 0; j < 8; j++) hp.push(EDGE[j][0], EDGE[j][1]);
    fold(h, (u64)hp.len());
    t = hp.peek();
    fold(h, (u64)t->key);
    fold(h, (u64)t->value);

    // The smallest entries, in order.
    u64 takes = std::min<u64>(len + 8, 72);
    for (u64 j = 0; j < takes; j++) {
        t = hp.pop();
        fold(h, t ? 1 : 0);
        fold(h, (u64)t->key);
        fold(h, (u64)t->value);
    }
    fold(h, (u64)hp.len());

    // replace and push_pop, with a new entry that is smaller than everything
    // and one that is larger than everything.
    t = hp.replace(I64_MIN, I64_MIN);
    fold(h, t ? 1 : 0);
    if (t) {
        fold(h, (u64)t->key);
        fold(h, (u64)t->value);
    }
    t = hp.replace(I64_MAX, I64_MAX);
    fold(h, (u64)t->key);
    fold(h, (u64)t->value);
    Entry e = hp.push_pop(I64_MIN, I64_MIN);
    fold(h, (u64)e.key);
    fold(h, (u64)e.value);
    e = hp.push_pop(I64_MAX, I64_MAX);
    fold(h, (u64)e.key);
    fold(h, (u64)e.value);
    fold(h, (u64)hp.len());

    if (len + 8 <= 72) {  // small heap: empty it completely
        while ((t = hp.pop())) {
            fold(h, (u64)t->key);
            fold(h, (u64)t->value);
        }
        fold(h, (u64)hp.len());
        t = hp.peek();
        fold(h, t ? 1 : 0);
        t = hp.pop();
        fold(h, t ? 1 : 0);
        e = hp.push_pop(3, 4);  // on an empty heap: returns the new entry
        fold(h, (u64)e.key);
        fold(h, (u64)e.value);
        fold(h, (u64)hp.len());
        t = hp.replace(1, 2);  // on an empty heap: adds the entry
        fold(h, t ? 1 : 0);
        hp.push(1, 1);
        t = hp.pop();
        fold(h, (u64)t->key);
        fold(h, (u64)t->value);
        fold(h, (u64)hp.len());
    }
    return h;
}

struct Result {
    u64 ops, ns, checksum, verify;
};

// ------------------------------------------------------------------ cases

// push_random:     8 rounds of n pushes of random keys into an empty heap.
// push_descending: 6 rounds of n pushes of descending keys, so that every
//                  new entry travels all the way up to the root.
// Each round builds a new heap; the previous one is destroyed outside the
// timed region.
static Result case_push(const char* name, u64 n, bool descending) {
    const u64 rounds = descending ? 6 : 8;
    std::vector<i64> ks(n), vs(n);
    for (u64 i = 0; i < n; i++) {
        ks[i] = descending ? (i64)(2 * (n - i)) : key_at(i);
        vs[i] = val_of(ks[i]);
    }
    u64 acc = 0, ns = 0, h = FOLD_INIT;
    for (u64 round = 0; round < rounds; round++) {
        Heap hp;
        u64 t0 = now_ns();
        for (u64 i = 0; i < n; i++) {
            hp.push(ks[i], vs[i]);
        }
        ns += now_ns() - t0;
        acc += (u64)hp.len();
        std::optional<Entry> t = hp.peek();
        fold(h, (u64)t->key);
        fold(h, (u64)t->value);
        if (round + 1 == rounds) fold(h, verify_full(name, n, hp));
    }
    return {rounds * n, ns, acc, h};
}

// build: 12 rounds that each build a heap of n entries from arrays in random
// order.
static Result case_build(const char* name, u64 n) {
    const u64 rounds = 12;
    std::vector<i64> ks(n), vs(n);
    for (u64 i = 0; i < n; i++) {
        ks[i] = key_at(i);
        vs[i] = val_of(ks[i]);
    }
    u64 acc = 0, ns = 0, h = FOLD_INIT;
    for (u64 round = 0; round < rounds; round++) {
        u64 t0 = now_ns();
        Heap hp(ks.data(), vs.data(), n);
        ns += now_ns() - t0;
        acc += (u64)hp.len();
        std::optional<Entry> t = hp.peek();
        fold(h, (u64)t->key);
        fold(h, (u64)t->value);
        if (round + 1 == rounds) fold(h, verify_full(name, n, hp));
    }
    return {rounds * n, ns, acc, h};
}

// pop_all: pop every entry of a heap of n entries (the second half of a heap
// sort), leaving an empty heap that must still be usable.
static Result case_pop_all(const char* name, u64 n) {
    std::vector<i64> ks(n), vs(n);
    for (u64 i = 0; i < n; i++) {
        ks[i] = key_at(i);
        vs[i] = val_of(ks[i]);
    }
    Heap hp(ks.data(), vs.data(), n);
    u64 acc = 0;
    u64 t0 = now_ns();
    for (u64 j = 0; j < n; j++) {
        std::optional<Entry> e = hp.pop();
        take(acc, j, e->key, e->value);
    }
    u64 ns = now_ns() - t0;
    return {n, ns, acc, verify_full(name, n, hp)};
}

// hold:    n times, pop the smallest entry and push a new one (the "hold"
//          model of a simulation's event queue), on a heap of n entries.
// replace: the same workload with one replace() per step.
// Step j adds an entry whose key lies a random distance above (j + 1) * 4096,
// which is roughly where the smallest key is by then.
static Result case_hold(const char* name, u64 n, bool use_replace) {
    const u64 step = 4096;
    u64 span = n * step;        // the initial keys are spread over [0, span)
    u64 ahead = span / 8 + 1;   // new keys land in the lowest eighth of that
    std::vector<i64> ks(n), vs(n), nk(n), nv(n);
    for (u64 i = 0; i < n; i++) {
        u64 r = rnd(4, i);
        ks[i] = (i64)(r % span);
        vs[i] = (i64)(mix64(r) | 1);
    }
    for (u64 j = 0; j < n; j++) {
        u64 r = rnd(5, j);
        nk[j] = (i64)((j + 1) * step + r % ahead);
        nv[j] = (i64)(mix64(r) | 1);
    }
    Heap hp(ks.data(), vs.data(), n);
    u64 acc = 0;
    u64 t0 = now_ns();
    if (use_replace) {
        for (u64 j = 0; j < n; j++) {
            std::optional<Entry> e = hp.replace(nk[j], nv[j]);
            take(acc, j, e->key, e->value);
        }
    } else {
        for (u64 j = 0; j < n; j++) {
            std::optional<Entry> e = hp.pop();
            take(acc, j, e->key, e->value);
            hp.push(nk[j], nv[j]);
        }
    }
    u64 ns = now_ns() - t0;
    return {n, ns, acc, verify_full(name, n, hp)};
}

// merge: a k-way merge of k = min(n, 4096) sorted runs holding 4n entries in
// total. The heap holds the next entry of every run, with the run's number
// as its value. Each step looks at the smallest entry and replaces it with
// the next entry of the same run, or pops it when that run is used up. The
// heap stays small enough for the CPU caches.
static Result case_merge(const char* name, u64 n) {
    u64 k = std::min<u64>(n, 4096);
    u64 per = 4 * n / k;  // entries per run
    // Run r is rk[r * per .. (r + 1) * per), ascending.
    std::vector<i64> rk(k * per);
    std::vector<u64> pos(k), end(k);
    Heap hp;
    for (u64 r = 0; r < k; r++) {
        u64 key = rnd(6, r) % 1024;
        for (u64 i = 0; i < per; i++) {
            rk[r * per + i] = (i64)key;
            key += rnd(7, r * per + i) % 1024 + 1;
        }
        hp.push(rk[r * per], (i64)r);  // the run's first entry
        pos[r] = r * per + 1;
        end[r] = (r + 1) * per;
    }
    u64 count = k * per;
    u64 acc = 0;
    u64 t0 = now_ns();
    for (u64 j = 0; j < count; j++) {
        std::optional<Entry> t = hp.peek();
        u64 r = (u64)t->value;
        std::optional<Entry> e;
        if (pos[r] < end[r]) {
            e = hp.replace(rk[pos[r]], (i64)r);
            pos[r]++;
        } else {
            e = hp.pop();
        }
        take(acc, j, e->key, e->value);
    }
    u64 ns = now_ns() - t0;
    return {count, ns, acc, verify_full(name, n, hp)};
}

// top_k: keep the k = max(1, n / 4) largest of a stream of 4n random
// entries: push the first k, then push_pop each of the others, which drops
// the smallest of the k + 1.
static Result case_top_k(const char* name, u64 n) {
    u64 k = std::max<u64>(1, n / 4);
    u64 count = 4 * n;
    std::vector<i64> ks(count), vs(count);
    for (u64 j = 0; j < count; j++) {
        ks[j] = key_at(j);
        vs[j] = val_of(ks[j]);
    }
    Heap hp;
    u64 acc = 0;
    u64 t0 = now_ns();
    for (u64 j = 0; j < k; j++) {
        hp.push(ks[j], vs[j]);
    }
    for (u64 j = k; j < count; j++) {
        Entry e = hp.push_pop(ks[j], vs[j]);
        take(acc, j, e.key, e.value);
    }
    u64 ns = now_ns() - t0;
    return {count, ns, acc, verify_full(name, n, hp)};
}

// sort_blocks: 2 passes that sort the n entries in blocks of 1024: push a
// block, pop it all, then the next block, on one heap that is emptied again
// and again and stays inside the CPU caches.
static Result case_sort_blocks(const char* name, u64 n) {
    const u64 passes = 2, block = 1024;
    std::vector<i64> ks(n), vs(n);
    for (u64 i = 0; i < n; i++) {
        ks[i] = key_at(i);
        vs[i] = val_of(ks[i]);
    }
    Heap hp;
    u64 acc = 0;
    u64 t0 = now_ns();
    for (u64 pass = 0; pass < passes; pass++) {
        for (u64 lo = 0; lo < n; lo += block) {
            u64 hi = std::min<u64>(n, lo + block);
            for (u64 i = lo; i < hi; i++) {
                hp.push(ks[i], vs[i]);
            }
            for (u64 i = lo; i < hi; i++) {
                std::optional<Entry> e = hp.pop();
                take(acc, i, e->key, e->value);
            }
        }
    }
    u64 ns = now_ns() - t0;
    return {passes * 2 * n, ns, acc, verify_full(name, n, hp)};
}

enum : u8 { OP_PUSH = 0, OP_POP = 1, OP_PEEK = 2 };

// mixed: a stream of 2n operations on a heap of n entries: 50% push, 40% pop,
// 10% peek. Keys are drawn from a domain of n / 16 values, so many entries
// share a key and are ordered by their values.
static Result case_mixed(const char* name, u64 n) {
    u64 domain = n / 16 + 1;
    u64 count = 2 * n;
    std::vector<i64> ks(n), vs(n);
    for (u64 i = 0; i < n; i++) {
        u64 r = rnd(8, i);
        ks[i] = (i64)(r % domain);
        vs[i] = (i64)(mix64(r) | 1);
    }
    std::vector<u8> op(count);
    std::vector<i64> a(count), b(count);
    for (u64 j = 0; j < count; j++) {
        u64 r = rnd(9, j);
        u64 p = r % 100;
        a[j] = (i64)((r >> 8) % domain);
        b[j] = (i64)(mix64(r) | 1);
        op[j] = p < 50 ? OP_PUSH : p < 90 ? OP_POP : OP_PEEK;
    }
    Heap hp(ks.data(), vs.data(), n);
    u64 acc = 0;
    u64 t0 = now_ns();
    for (u64 j = 0; j < count; j++) {
        switch (op[j]) {
            case OP_PUSH:
                hp.push(a[j], b[j]);
                break;
            case OP_POP:
                if (std::optional<Entry> e = hp.pop()) take(acc, j, e->key, e->value);
                break;
            default:
                if (std::optional<Entry> e = hp.peek()) take(acc, j, e->key, e->value);
        }
    }
    u64 ns = now_ns() - t0;
    return {count, ns, acc, verify_full(name, n, hp)};
}

// ------------------------------------------------------------------- main

static const char* CASES[] = {
    "push_random", "push_descending", "build", "pop_all", "hold",
    "replace",     "merge",           "top_k", "sort_blocks", "mixed",
};

static Result run_case(const char* name, u64 n) {
    std::string c = name;
    if (c == "push_random") return case_push(name, n, false);
    if (c == "push_descending") return case_push(name, n, true);
    if (c == "build") return case_build(name, n);
    if (c == "pop_all") return case_pop_all(name, n);
    if (c == "hold") return case_hold(name, n, false);
    if (c == "replace") return case_hold(name, n, true);
    if (c == "merge") return case_merge(name, n);
    if (c == "top_k") return case_top_k(name, n);
    if (c == "sort_blocks") return case_sort_blocks(name, n);
    if (c == "mixed") return case_mixed(name, n);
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
