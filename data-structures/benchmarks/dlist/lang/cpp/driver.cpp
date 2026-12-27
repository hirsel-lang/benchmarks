// Doubly linked list benchmark driver (C++). This is the canonical driver:
// the drivers for every other language are line-for-line ports of this file
// and must produce identical "checksum" and "verify" values for a correct
// list.
//
// usage: driver <case|all> <n> <reps> <warmup>
//
// For each repetition of each case, prints one JSON line:
//   {"case":"traverse","n":1000,"rep":0,"warmup":true,"ops":2000,
//    "ns":12345,"checksum":"...","verify":"..."}
//
// Each repetition has three parts:
//   setup   (untimed)  build the workload arrays and, if needed, the list
//   timed   (timed)    a tight loop of list operations; results are summed
//                      into "checksum" (wrapping u64 arithmetic). A few cases
//                      run it in several rounds and add the times up; the
//                      work between rounds is untimed
//   verify  (untimed)  walk the list; results are hashed into "verify"
//
// Handles are opaque to the driver: it stores them, passes them back, and
// compares them with each other and with 0. They never enter a checksum.

#include "dlist.hpp"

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

// The value of the i-th element a case creates.
static inline i64 val_at(u64 i) { return (i64)mix64(i ^ 0x5A5A5A5A5A5A5A5AULL); }

// Hash the observable state of the list: its length, every value from front
// to back and from back to front, then the results of a few operations at
// both ends. Every link is checked against its neighbour's. The list is left
// as it was found.
static u64 verify_full(const char* case_name, u64 n, DList& l) {
    u64 h = FOLD_INIT;
    u64 len = (u64)l.len();
    fold(h, len);

    u64 count = 0, before = 0;
    for (u64 x = l.front(); x != 0; x = l.next(x)) {
        if (count == len) fail(case_name, n, "walking next() from front() visits more than len() nodes");
        if (l.prev(x) != before) {
            fail(case_name, n,
                 "prev() of the node at position " + std::to_string(count) +
                     " is not the node before it");
        }
        fold(h, (u64)l.get(x));
        before = x;
        count++;
    }
    if (count != len) {
        fail(case_name, n,
             "walking next() from front() visits " + std::to_string(count) + " nodes, but len() = " +
                 std::to_string(len));
    }
    if (l.back() != before) fail(case_name, n, "back() is not the last node reached by next()");

    u64 after = 0;
    count = 0;
    for (u64 x = l.back(); x != 0; x = l.prev(x)) {
        if (count == len) fail(case_name, n, "walking prev() from back() visits more than len() nodes");
        if (l.next(x) != after) {
            fail(case_name, n,
                 "next() of the node " + std::to_string(count) +
                     " places from the back is not the node after it");
        }
        fold(h, (u64)l.get(x));
        after = x;
        count++;
    }
    if (count != len) {
        fail(case_name, n,
             "walking prev() from back() visits " + std::to_string(count) + " nodes, but len() = " +
                 std::to_string(len));
    }
    if (l.front() != after) fail(case_name, n, "front() is not the last node reached by prev()");

    // Operations at both ends, undone again.
    u64 a = l.push_front(I64_MIN);
    u64 b = l.push_back(I64_MAX);
    fold(h, (u64)l.get(l.front()));
    fold(h, (u64)l.get(l.back()));
    u64 c = l.insert_after(a, 7);
    u64 d = l.insert_before(b, -7);
    fold(h, (u64)l.len());
    fold(h, (u64)l.get(l.next(a)));
    fold(h, (u64)l.get(l.prev(b)));
    fold(h, l.next(a) == c ? 1 : 0);
    fold(h, l.prev(b) == d ? 1 : 0);
    l.move_to_front(d);
    fold(h, l.front() == d ? 1 : 0);
    fold(h, l.next(d) == a ? 1 : 0);
    fold(h, l.prev(a) == d ? 1 : 0);
    l.move_to_front(d);  // already the first: nothing changes
    fold(h, (u64)l.get(l.front()));
    fold(h, l.prev(l.front()) == 0 ? 1 : 0);
    fold(h, l.next(l.back()) == 0 ? 1 : 0);
    fold(h, (u64)l.len());
    fold(h, (u64)l.remove(c));
    fold(h, (u64)l.remove(a));
    std::optional<i64> v = l.pop_front();  // d
    fold(h, v ? 1 : 0);
    fold(h, (u64)*v);
    v = l.pop_back();  // b
    fold(h, v ? 1 : 0);
    fold(h, (u64)*v);
    fold(h, (u64)l.len());
    if (len == 0) {
        v = l.pop_front();
        fold(h, v ? 1 : 0);
        v = l.pop_back();
        fold(h, v ? 1 : 0);
        fold(h, l.front() == 0 ? 1 : 0);
        fold(h, l.back() == 0 ? 1 : 0);
    }
    return h;
}

// Append val_at(0..n) in order, keeping the handles (untimed setup). With a
// pool or a bump allocator the nodes end up in memory in list order.
static void build_sequential(DList& l, std::vector<u64>& hs, u64 n) {
    for (u64 i = 0; i < n; i++) hs[i] = l.push_back(val_at(i));
}

// Where the j-th element of a scattered list goes: next to a random earlier
// element (`at` is that element's number, `side` says before or after).
static void scatter_plan(std::vector<u64>& at, std::vector<u8>& side, u64 n) {
    at[0] = 0;
    side[0] = 0;
    for (u64 j = 1; j < n; j++) {
        u64 r = rnd(1, j);
        at[j] = (r >> 1) % j;
        side[j] = (u8)(r & 1);
    }
}

// Build a list of n elements in which every element is inserted next to a
// random earlier one (untimed setup). The order of the list is then
// unrelated to the order in which the nodes were created.
static void build_scattered(DList& l, std::vector<u64>& hs, u64 n) {
    std::vector<u64> at(n);
    std::vector<u8> side(n);
    scatter_plan(at, side, n);
    hs[0] = l.push_back(val_at(0));
    for (u64 j = 1; j < n; j++) {
        hs[j] = side[j] ? l.insert_after(hs[at[j]], val_at(j)) : l.insert_before(hs[at[j]], val_at(j));
    }
}

struct Result {
    u64 ops, ns, checksum, verify;
};

// ------------------------------------------------------------------ cases

// push_back: 20 rounds of n appends to an empty list. Each round builds
// a new list; the previous one is destroyed outside the timed region.
static Result case_push_back(const char* name, u64 n) {
    const u64 rounds = 20;
    std::vector<i64> vs(n);
    std::vector<u64> hs(n);
    for (u64 i = 0; i < n; i++) vs[i] = val_at(i);
    u64 acc = 0, ns = 0, h = FOLD_INIT;
    for (u64 round = 0; round < rounds; round++) {
        DList l;
        u64 t0 = now_ns();
        for (u64 i = 0; i < n; i++) {
            hs[i] = l.push_back(vs[i]);
        }
        ns += now_ns() - t0;
        acc += (u64)l.len();
        fold(h, (u64)l.get(hs[n / 2]));
        if (round + 1 == rounds) fold(h, verify_full(name, n, l));
    }
    return {rounds * n, ns, acc, h};
}

// insert_random: 4 rounds that each build a list of n elements by inserting
// every element immediately before or after a random element that is
// already in the list. Each round builds a new list.
static Result case_insert_random(const char* name, u64 n) {
    const u64 rounds = 4;
    std::vector<u64> at(n), hs(n);
    std::vector<u8> side(n);
    std::vector<i64> vs(n);
    scatter_plan(at, side, n);
    for (u64 i = 0; i < n; i++) vs[i] = val_at(i);
    u64 acc = 0, ns = 0, h = FOLD_INIT;
    for (u64 round = 0; round < rounds; round++) {
        DList l;
        hs[0] = l.push_back(vs[0]);
        u64 t0 = now_ns();
        for (u64 j = 1; j < n; j++) {
            hs[j] = side[j] ? l.insert_after(hs[at[j]], vs[j]) : l.insert_before(hs[at[j]], vs[j]);
        }
        ns += now_ns() - t0;
        acc += (u64)l.len();
        if (round + 1 == rounds) fold(h, verify_full(name, n, l));
    }
    return {rounds * n, ns, acc, h};
}

// traverse:            walk a scattered list front to back and back to
//                      front, reading every value.
// traverse_sequential: the same on a list built by appending, 24 times over.
static Result case_traverse(const char* name, u64 n, bool scattered) {
    const u64 passes = scattered ? 1 : 24;
    DList l;
    std::vector<u64> hs(n);
    if (scattered) {
        build_scattered(l, hs, n);
    } else {
        build_sequential(l, hs, n);
    }
    u64 acc = 0;
    u64 t0 = now_ns();
    for (u64 pass = 0; pass < passes; pass++) {
        for (u64 x = l.front(); x != 0; x = l.next(x)) {
            acc += (u64)l.get(x);
        }
        for (u64 x = l.back(); x != 0; x = l.prev(x)) {
            acc += (u64)l.get(x) ^ 1;
        }
    }
    u64 ns = now_ns() - t0;
    return {passes * 2 * n, ns, acc, verify_full(name, n, l)};
}

// remove_random: 6 rounds that each remove all n elements of a list in
// random order, leaving an empty list that must still be usable. Each round
// starts from a newly built list (untimed).
static Result case_remove_random(const char* name, u64 n) {
    const u64 rounds = 6;
    std::vector<u64> hs(n), d(n), order(n);
    for (u64 j = 0; j < n; j++) order[j] = j;
    for (u64 j = n - 1; j > 0; j--) {  // a random permutation (Fisher-Yates)
        std::swap(order[j], order[rnd(2, j) % (j + 1)]);
    }
    u64 acc = 0, ns = 0, h = FOLD_INIT;
    for (u64 round = 0; round < rounds; round++) {
        DList l;
        build_sequential(l, hs, n);
        for (u64 j = 0; j < n; j++) d[j] = hs[order[j]];
        u64 t0 = now_ns();
        for (u64 j = 0; j < n; j++) {
            acc += (u64)l.remove(d[j]) ^ j;
        }
        ns += now_ns() - t0;
        if (round + 1 == rounds) {
            fold(h, verify_full(name, n, l));
            u64 again = std::min<u64>(n, 100);  // an emptied list must be usable again
            for (u64 i = 0; i < again; i++) {
                if (i & 1) l.push_front(val_at(i)); else l.push_back(val_at(i));
            }
            fold(h, verify_full(name, n, l));
        }
    }
    return {rounds * n, ns, acc, h};
}

// move_to_front: 6n times (6 passes over n random picks), move a random
// element to the front of a scattered list of n elements. This is what a
// least-recently-used cache does on every access.
static Result case_move_to_front(const char* name, u64 n) {
    const u64 passes = 6;
    DList l;
    std::vector<u64> hs(n), q(n);
    build_scattered(l, hs, n);
    for (u64 j = 0; j < n; j++) q[j] = hs[rnd(3, j) % n];
    u64 t0 = now_ns();
    for (u64 pass = 0; pass < passes; pass++) {
        for (u64 j = 0; j < n; j++) {
            l.move_to_front(q[j]);
        }
    }
    u64 ns = now_ns() - t0;
    u64 acc = 0, i = 0;  // the checksum looks at the first elements afterwards
    for (u64 x = l.front(); x != 0 && i < 1000; x = l.next(x), i++) {
        acc += (u64)l.get(x) ^ i;
    }
    return {passes * n, ns, acc, verify_full(name, n, l)};
}

// queue: a first-in, first-out queue holding n / 8 elements: 16n times,
// append one element and remove the first.
static Result case_queue(const char* name, u64 n) {
    const u64 passes = 16;
    u64 held = std::max<u64>(1, n / 8);
    std::vector<i64> vs(n);
    for (u64 i = 0; i < n; i++) vs[i] = val_at(n + i);
    DList l;
    for (u64 i = 0; i < held; i++) l.push_back(val_at(i));
    u64 acc = 0;
    u64 t0 = now_ns();
    for (u64 pass = 0; pass < passes; pass++) {
        for (u64 i = 0; i < n; i++) {
            l.push_back(vs[i]);
            acc += (u64)*l.pop_front() ^ i;
        }
    }
    u64 ns = now_ns() - t0;
    return {passes * 2 * n, ns, acc, verify_full(name, n, l)};
}

// josephus: 6 rounds of the Josephus problem: walk round and round a
// list of n elements, removing every third one, until none is left. Each
// round starts from a newly built list (untimed).
static Result case_josephus(const char* name, u64 n) {
    const u64 rounds = 6;
    std::vector<u64> hs(n);
    u64 acc = 0, ns = 0, h = FOLD_INIT;
    for (u64 round = 0; round < rounds; round++) {
        DList l;
        build_sequential(l, hs, n);
        u64 t0 = now_ns();
        u64 x = l.front();
        for (u64 i = 0; i < n; i++) {
            for (u64 s = 0; s < 2; s++) {  // skip two, wrapping around
                x = l.next(x);
                if (x == 0) x = l.front();
            }
            u64 nx = l.next(x);
            acc += (u64)l.remove(x) ^ i;
            x = nx != 0 ? nx : l.front();
        }
        ns += now_ns() - t0;
        if (round + 1 == rounds) fold(h, verify_full(name, n, l));
    }
    return {rounds * n, ns, acc, h};
}

// deque: 8 rounds that each add n elements, alternately at the back
// and at the front of an empty list, then remove them all, alternately from
// the front and from the back.
static Result case_deque(const char* name, u64 n) {
    const u64 rounds = 8;
    std::vector<i64> vs(n);
    for (u64 i = 0; i < n; i++) vs[i] = val_at(i);
    u64 acc = 0, ns = 0, h = FOLD_INIT;
    for (u64 round = 0; round < rounds; round++) {
        DList l;
        u64 t0 = now_ns();
        for (u64 i = 0; i < n; i++) {
            if (i & 1) l.push_front(vs[i]); else l.push_back(vs[i]);
        }
        for (u64 i = 0; i < n; i++) {
            std::optional<i64> v = (i & 1) ? l.pop_back() : l.pop_front();
            acc += (u64)*v ^ i;
        }
        ns += now_ns() - t0;
        if (round + 1 == rounds) fold(h, verify_full(name, n, l));
    }
    return {rounds * 2 * n, ns, acc, h};
}

enum : u8 { OP_AFTER = 0, OP_BEFORE = 1, OP_REMOVE = 2, OP_GET = 3, OP_MOVE = 4 };

// mixed: a stream of 3n operations on random elements of a list of n
// elements: 30% insert_after, 10% insert_before, 30% remove, 20% get, 10%
// move_to_front. The driver keeps the handles of all live elements in an
// array; `at` says which of them an operation works on.
static Result case_mixed(const char* name, u64 n) {
    u64 count = 3 * n;
    std::vector<u64> hs(n + count);
    std::vector<u8> op(count);
    std::vector<u64> at(count);
    std::vector<i64> vs(count);
    u64 live = n;
    for (u64 j = 0; j < count; j++) {
        u64 r = rnd(9, j);
        u64 p = r % 100;
        at[j] = (r >> 8) % live;
        vs[j] = (i64)mix64(r);
        if (p < 30) {
            op[j] = OP_AFTER;
            live++;
        } else if (p < 40) {
            op[j] = OP_BEFORE;
            live++;
        } else if (p < 70 && live > 1) {
            op[j] = OP_REMOVE;
            live--;
        } else if (p < 90) {
            op[j] = OP_GET;
        } else {
            op[j] = OP_MOVE;
        }
    }
    DList l;
    build_sequential(l, hs, n);
    live = n;
    u64 acc = 0;
    u64 t0 = now_ns();
    for (u64 j = 0; j < count; j++) {
        u64 x = hs[at[j]];
        switch (op[j]) {
            case OP_AFTER:
                hs[live++] = l.insert_after(x, vs[j]);
                break;
            case OP_BEFORE:
                hs[live++] = l.insert_before(x, vs[j]);
                break;
            case OP_REMOVE:
                acc += (u64)l.remove(x) ^ j;
                hs[at[j]] = hs[--live];
                break;
            case OP_GET:
                acc += (u64)l.get(x) ^ j;
                break;
            default:
                l.move_to_front(x);
        }
    }
    u64 ns = now_ns() - t0;
    acc += (u64)l.len();
    return {count, ns, acc, verify_full(name, n, l)};
}

// ------------------------------------------------------------------- main

static const char* CASES[] = {
    "push_back", "insert_random", "traverse", "traverse_sequential", "remove_random",
    "move_to_front", "queue", "josephus", "deque", "mixed",
};

static Result run_case(const char* name, u64 n) {
    std::string c = name;
    if (c == "push_back") return case_push_back(name, n);
    if (c == "insert_random") return case_insert_random(name, n);
    if (c == "traverse") return case_traverse(name, n, true);
    if (c == "traverse_sequential") return case_traverse(name, n, false);
    if (c == "remove_random") return case_remove_random(name, n);
    if (c == "move_to_front") return case_move_to_front(name, n);
    if (c == "queue") return case_queue(name, n);
    if (c == "josephus") return case_josephus(name, n);
    if (c == "deque") return case_deque(name, n);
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
