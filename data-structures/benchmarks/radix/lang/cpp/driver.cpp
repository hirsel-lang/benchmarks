// Radix tree benchmark driver (C++). This is the canonical driver: the
// drivers for every other language are line-for-line ports of this file and
// must produce identical "checksum" and "verify" values for a correct radix
// tree.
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
// tree receives each key as a view (std::span) into that buffer and must
// copy whatever it keeps.

#include "radix.hpp"

#include <algorithm>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <limits>
#include <optional>
#include <span>
#include <string>
#include <vector>

using u64 = std::uint64_t;
using i64 = std::int64_t;
using u8 = std::uint8_t;
using Key = std::span<const u8>;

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

// The value first stored for workload key i (any i64, also negative).
static inline i64 val_at(u64 i) { return (i64)mix64(i ^ 0x5DEECE66DULL); }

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

static std::vector<u8> SEG[2][4][32];

static void make_segments() {
    for (u64 bin = 0; bin < 2; bin++) {
        for (u64 level = 0; level < 4; level++) {
            u64 count = level == 0 ? 16 : 32;
            for (u64 d = 0; d < count; d++) {
                u64 r = rnd(100 + level, d);
                u64 len = 2 + r % 7;
                std::vector<u8>& s = SEG[bin][level][d];
                s.clear();
                for (u64 k = 0; k < len; k++) {
                    u64 x = k == 0 ? d >> 3 : k == 1 ? d & 7 : (r >> (5 * k + 3)) % 26;
                    u8 b;
                    if (bin == 1) {
                        b = (u8)(x % 2 == 0 ? x / 2 : 255 - x / 2);
                    } else {
                        b = (u8)('a' + x);
                    }
                    s.push_back(b);
                }
            }
        }
    }
}

static void append_bytes(std::vector<u8>& out, const std::vector<u8>& s) {
    out.insert(out.end(), s.begin(), s.end());
}

// Append v in decimal (no leading zeros; "0" for 0).
static void append_decimal(std::vector<u8>& out, u64 v) {
    u8 digits[20];
    u64 c = 0;
    do {
        digits[c++] = (u8)('0' + v % 10);
        v /= 10;
    } while (v > 0);
    while (c > 0) out.push_back(digits[--c]);
}

// Append workload key i.
static void append_key(std::vector<u8>& out, u64 i) {
    u64 d0 = i % 16;
    u64 r = i / 16;
    u64 m = d0 % 4;
    u64 bin = (d0 == 3 || d0 == 14) ? 1 : 0;
    append_bytes(out, SEG[bin][0][d0]);
    for (u64 level = 1; level <= m; level++) {
        out.push_back('/');
        append_bytes(out, SEG[bin][level][r % 32]);
        r /= 32;
    }
    if (r > 0) {
        out.push_back('/');
        append_decimal(out, r);
    }
}

// Many keys in one contiguous buffer: key j is bytes[off[j] .. off[j + 1]).
// Append a key's bytes to `bytes`, then call close().
struct KeyList {
    std::vector<u8> bytes;
    std::vector<u64> off{0};
    void close() { off.push_back(bytes.size()); }
    u64 count() const { return off.size() - 1; }
    u64 last_len() const { return bytes.size() - off.back(); }  // of the key being built
    Key operator[](u64 j) const { return Key(bytes.data() + off[j], off[j + 1] - off[j]); }
};

// Workload keys 0 .. count-1.
static KeyList workload_keys(u64 count) {
    KeyList kl;
    for (u64 i = 0; i < count; i++) {
        append_key(kl.bytes, i);
        kl.close();
    }
    return kl;
}

// Insert keys[i] with val_at(i) for every i, in index order (untimed setup).
static void fill(RadixTree& t, const KeyList& keys) {
    for (u64 i = 0; i < keys.count(); i++) {
        t.insert(keys[i], val_at(i));
    }
}

// A pseudo-random permutation of 0 .. n-1 (Fisher-Yates driven by `salt`).
static std::vector<u64> permutation(u64 n, u64 salt) {
    std::vector<u64> p(n);
    for (u64 i = 0; i < n; i++) p[i] = i;
    for (u64 i = n; i > 1; i--) {
        u64 j = rnd(salt, i) % i;
        std::swap(p[i - 1], p[j]);
    }
    return p;
}

// --------------------------------------------------------------- checking

static std::vector<u8> bytes_of(const char* s) {
    return std::vector<u8>(s, s + std::strlen(s));
}

static std::vector<u8> repeat_byte(u8 b, u64 count) { return std::vector<u8>(count, b); }

static Key view(const std::vector<u8>& v) { return Key(v.data(), v.size()); }

// node_count() and height() must be possible for a compressed trie of len
// keys: it has the root plus at most 2 * len - 1 further nodes, at least one
// node per key, and every edge consumes at least one byte of a key of at
// most 255 bytes, and at least one key below each step.
static void check_shape(const char* case_name, u64 n, u64 len, u64 nodes, u64 height) {
    u64 lo = std::max<u64>(1, len);
    u64 hi = std::max<u64>(1, 2 * len);
    if (nodes < lo || nodes > hi) {
        fail(case_name, n,
             "node_count() = " + std::to_string(nodes) + " is impossible for a compressed trie of " +
                 std::to_string(len) + " keys (it must lie between " + std::to_string(lo) +
                 " and " + std::to_string(hi) + ")");
    }
    if (height > len || height > 255) {
        fail(case_name, n,
             "height() = " + std::to_string(height) + " is impossible for a compressed trie of " +
                 std::to_string(len) + " keys of at most 255 bytes");
    }
}

static void expect(const char* case_name, u64 n, bool ok, const std::string& what) {
    if (!ok) fail(case_name, n, "small tree: " + what);
}

static void expect_shape(const char* case_name, u64 n, RadixTree& s, u64 len, u64 nodes,
                         u64 height, const char* after) {
    std::string where = std::string(" after ") + after;
    expect(case_name, n, (u64)s.len() == len,
           "len() = " + std::to_string(s.len()) + ", expected " + std::to_string(len) + where);
    expect(case_name, n, (u64)s.node_count() == nodes,
           "node_count() = " + std::to_string(s.node_count()) + ", expected " +
               std::to_string(nodes) + where);
    expect(case_name, n, (u64)s.height() == height,
           "height() = " + std::to_string(s.height()) + ", expected " + std::to_string(height) +
               where);
}

static const char* WORDS[7] = {"romane", "romanus", "romulus", "rubens",
                               "ruber",  "rubicon", "rubicundus"};

// A small tree with known shape, built and taken apart again: checks
// node_count() and height() exactly against the definition in the
// specification, including the splits and merges.
static u64 check_small_tree(const char* case_name, u64 n) {
    u64 h = FOLD_INIT;
    RadixTree s;
    std::vector<u8> e;
    i64 out[16];
    expect_shape(case_name, n, s, 0, 1, 0, "new()");
    expect(case_name, n, !s.get(view(e)), "get(\"\") on an empty tree found a value");
    expect(case_name, n, s.prefix_count(view(e)) == 0, "prefix_count(\"\") on an empty tree");
    expect(case_name, n, s.prefix_values(view(e), out, 16) == 0,
           "prefix_values(\"\") on an empty tree");
    expect(case_name, n, !s.longest_prefix(view(bytes_of("rom"))),
           "longest_prefix on an empty tree found a key");
    expect(case_name, n, !s.remove(view(bytes_of("rom"))), "remove on an empty tree");

    for (u64 j = 0; j < 7; j++) {
        expect(case_name, n, s.insert(view(bytes_of(WORDS[j])), (i64)j + 1),
               std::string("insert(\"") + WORDS[j] + "\") of a new key returned false");
    }
    // root, r, rom, roman, romane, romanus, romulus, rub, rube, rubens,
    // ruber, rubic, rubicon, rubicundus
    expect_shape(case_name, n, s, 7, 14, 4, "inserting romane romanus romulus rubens ruber rubicon rubicundus");
    s.insert(view(bytes_of("rom")), 10);  // a key at an existing branching node
    expect_shape(case_name, n, s, 8, 14, 4, "inserting rom");
    s.insert(view(bytes_of("ro")), 11);  // splits the edge r -> rom
    expect_shape(case_name, n, s, 9, 15, 5, "inserting ro");
    expect(case_name, n, !s.insert(view(bytes_of("ro")), 12),
           "insert(\"ro\") of a present key returned true");

    std::optional<Match> mt = s.longest_prefix(view(bytes_of("romanesque")));
    expect(case_name, n, mt && mt->length == 6 && mt->value == 1,
           "longest_prefix(\"romanesque\") should be romane (length 6, value 1)");
    mt = s.longest_prefix(view(bytes_of("romb")));
    expect(case_name, n, mt && mt->length == 3 && mt->value == 10,
           "longest_prefix(\"romb\") should be rom (length 3, value 10)");
    mt = s.longest_prefix(view(bytes_of("r")));
    expect(case_name, n, !mt, "longest_prefix(\"r\") should be absent");
    expect(case_name, n, s.prefix_count(view(bytes_of("rom"))) == 4, "prefix_count(\"rom\") != 4");
    expect(case_name, n, s.prefix_count(view(bytes_of("ru"))) == 4, "prefix_count(\"ru\") != 4");
    expect(case_name, n, s.prefix_count(view(bytes_of("rubi"))) == 2,
           "prefix_count(\"rubi\") != 2");
    expect(case_name, n, s.prefix_count(view(bytes_of("romanes"))) == 0,
           "prefix_count(\"romanes\") != 0");
    expect(case_name, n, s.prefix_count(view(e)) == 9, "prefix_count(\"\") != 9");
    u64 c = (u64)s.prefix_values(view(bytes_of("r")), out, 16);
    expect(case_name, n, c == 9, "prefix_values(\"r\", limit 16) did not return 9 values");
    // ro rom romane romanus romulus rubens ruber rubicon rubicundus
    const i64 order[9] = {12, 10, 1, 2, 3, 4, 5, 6, 7};
    for (u64 x = 0; x < 9; x++) {
        expect(case_name, n, out[x] == order[x],
               "prefix_values(\"r\") did not return the values in key order");
    }
    c = (u64)s.prefix_values(view(bytes_of("rub")), out, 3);
    expect(case_name, n, c == 3 && out[0] == 4 && out[1] == 5 && out[2] == 6,
           "prefix_values(\"rub\", limit 3) should be the values of rubens ruber rubicon");
    expect(case_name, n, s.prefix_values(view(bytes_of("rub")), out, 0) == 0,
           "prefix_values with limit 0 returned values");

    expect(case_name, n, s.remove(view(bytes_of("romulus"))), "remove(\"romulus\") returned false");
    expect_shape(case_name, n, s, 8, 14, 5, "removing romulus");
    s.remove(view(bytes_of("rom")));  // rom is left with one child: merged
    expect_shape(case_name, n, s, 7, 13, 4, "removing rom");
    s.remove(view(bytes_of("ro")));  // ro is left with one child: merged
    expect_shape(case_name, n, s, 6, 12, 4, "removing ro");
    s.remove(view(bytes_of("ruber")));
    expect_shape(case_name, n, s, 5, 10, 4, "removing ruber");
    s.remove(view(bytes_of("romane")));
    expect_shape(case_name, n, s, 4, 8, 4, "removing romane");
    s.remove(view(bytes_of("romanus")));  // r is left with one child: merged
    expect_shape(case_name, n, s, 3, 6, 3, "removing romanus");
    expect(case_name, n, !s.remove(view(bytes_of("romanus"))),
           "remove(\"romanus\") of an absent key returned true");
    expect(case_name, n, !s.remove(view(bytes_of("rub"))),
           "remove(\"rub\") of a key that is only a branching point returned true");
    s.remove(view(bytes_of("rubens")));
    expect_shape(case_name, n, s, 2, 4, 2, "removing rubens");
    s.remove(view(bytes_of("rubicon")));
    expect_shape(case_name, n, s, 1, 2, 1, "removing rubicon");
    mt = s.longest_prefix(view(bytes_of("rubicundusx")));
    expect(case_name, n, mt && mt->length == 10 && mt->value == 7,
           "longest_prefix(\"rubicundusx\") should be rubicundus (length 10, value 7)");
    s.remove(view(bytes_of("rubicundus")));
    expect_shape(case_name, n, s, 0, 1, 0, "removing every key");

    // The empty key lives at the root.
    expect(case_name, n, s.insert(view(e), I64_MIN), "insert(\"\") of a new key returned false");
    expect_shape(case_name, n, s, 1, 1, 0, "inserting the empty key into an empty tree");
    s.insert(view(bytes_of("a")), I64_MAX);
    expect_shape(case_name, n, s, 2, 2, 1, "inserting \"\" and \"a\"");
    mt = s.longest_prefix(view(bytes_of("b")));
    expect(case_name, n, mt && mt->length == 0 && mt->value == I64_MIN,
           "longest_prefix(\"b\") should be the empty key");
    s.remove(view(e));
    expect_shape(case_name, n, s, 1, 2, 1, "removing the empty key from {\"\", \"a\"}");
    std::optional<i64> v = s.get(view(bytes_of("a")));
    expect(case_name, n, v && *v == I64_MAX, "get(\"a\") lost its value");
    fold(h, (u64)s.len());
    return h;
}

// Keys inserted during verification. None of them is a workload key.
static std::vector<std::vector<u8>> special_keys() {
    std::vector<std::vector<u8>> ks;
    ks.push_back(repeat_byte(0x00, 1));
    ks.push_back(repeat_byte(0xFF, 1));
    ks.push_back(repeat_byte(0x00, 64));
    ks.push_back(repeat_byte(0x00, 255));
    ks.push_back(repeat_byte(0xFF, 255));
    std::vector<u8> alt;
    for (u64 x = 0; x < 32; x++) alt.push_back(x % 2 == 0 ? 0x00 : 0xFF);
    ks.push_back(alt);
    std::vector<u8> ext;  // a workload key extended by a 0x00 byte
    append_key(ext, 0);
    ext.push_back(0x00);
    ks.push_back(ext);
    std::vector<u8> one;  // the first byte of a workload key alone
    append_key(one, 0);
    one.resize(1);
    ks.push_back(one);
    return ks;
}

static const i64 SPECIAL_VALS[8] = {I64_MIN, I64_MAX, -1, 0, 1, I64_MIN + 1, 42, -42};

static void fold_match(u64& h, const std::optional<Match>& mt) {
    fold(h, mt ? 1 : 0);
    fold(h, mt ? (u64)mt->length : 0);
    fold(h, mt ? (u64)mt->value : 0);
}

// Hash the observable state of the tree: its length and shape, every value
// in key order, point lookups and prefix queries; then insert and remove
// special keys (the empty key, long runs of 0x00 and 0xFF bytes, extreme
// values) and check that the shape returns to what it was; check that the
// tree copies its keys; and check a small tree of known shape. The tree is
// left with the keys it had.
static u64 verify_full(const char* case_name, u64 n, RadixTree& t) {
    u64 h = FOLD_INIT;
    u64 len = (u64)t.len();
    fold(h, len);
    u64 nodes0 = (u64)t.node_count();
    u64 height0 = (u64)t.height();
    check_shape(case_name, n, len, nodes0, height0);
    fold(h, nodes0);
    fold(h, height0);

    // Every value, in key order.
    std::vector<u8> e;
    std::vector<i64> all(len + 1);
    u64 c = (u64)t.prefix_values(view(e), all.data(), len + 1);
    if (c != len) {
        fail(case_name, n,
             "prefix_values(\"\") returned " + std::to_string(c) + " values but len() = " +
                 std::to_string(len));
    }
    for (u64 x = 0; x < c; x++) fold(h, (u64)all[x]);
    u64 pc = (u64)t.prefix_count(view(e));
    if (pc != len) {
        fail(case_name, n,
             "prefix_count(\"\") = " + std::to_string(pc) + " but len() = " + std::to_string(len));
    }

    // Point lookups and prefix queries around workload keys.
    std::vector<i64> out(4097);
    for (u64 j = 0; j < 64; j++) {
        std::vector<u8> k;
        append_key(k, rnd(101, j) % (2 * n));
        std::optional<i64> v = t.get(view(k));
        fold(h, v ? 1 : 0);
        fold(h, v ? (u64)*v : 0);

        std::vector<u8> q = k;
        q.push_back('/');
        append_decimal(q, rnd(102, j) % 1000);
        fold_match(h, t.longest_prefix(view(q)));

        std::vector<u8> p = k;
        p.resize(rnd(103, j) % (k.size() + 1));
        u64 cnt = (u64)t.prefix_count(view(p));
        fold(h, cnt);
        u64 got = (u64)t.prefix_values(view(p), out.data(), 16);
        if (got != std::min<u64>(cnt, 16)) {
            fail(case_name, n,
                 "prefix_values with limit 16 returned " + std::to_string(got) +
                     " values for a prefix with prefix_count() = " + std::to_string(cnt));
        }
        for (u64 x = 0; x < got; x++) fold(h, (u64)out[x]);
        if (cnt < 4096) {
            got = (u64)t.prefix_values(view(p), out.data(), 4097);
            if (got != cnt) {
                fail(case_name, n,
                     "prefix_values returned " + std::to_string(got) +
                         " values for a prefix with prefix_count() = " + std::to_string(cnt));
            }
            for (u64 x = 0; x < got; x++) fold(h, (u64)out[x]);
        }
    }

    // The empty key.
    std::optional<i64> v = t.get(view(e));
    fold(h, v ? 1 : 0);
    fold(h, t.insert(view(e), I64_MIN) ? 1 : 0);
    fold(h, t.insert(view(e), I64_MAX) ? 1 : 0);  // replaces the value
    v = t.get(view(e));
    fold(h, v ? (u64)*v : 0);
    std::vector<u8> probe;
    append_key(probe, n);
    probe.push_back('~');
    fold_match(h, t.longest_prefix(view(probe)));  // at least the empty key
    fold_match(h, t.longest_prefix(view(e)));
    fold(h, (u64)t.prefix_count(view(e)));
    fold(h, (u64)t.len());
    fold(h, t.remove(view(e)) ? 1 : 0);
    fold(h, t.remove(view(e)) ? 1 : 0);  // already removed
    v = t.get(view(e));
    fold(h, v ? 1 : 0);

    // Special keys: runs of 0x00 and 0xFF up to the longest key, keys that
    // are prefixes of each other, a key that extends a workload key and a
    // one-byte key that splits an edge near the root.
    std::vector<std::vector<u8>> sk = special_keys();
    for (u64 j = 0; j < sk.size(); j++) fold(h, t.insert(view(sk[j]), SPECIAL_VALS[j]) ? 1 : 0);
    u64 len1 = (u64)t.len();
    u64 nodes1 = (u64)t.node_count();
    u64 height1 = (u64)t.height();
    check_shape(case_name, n, len1, nodes1, height1);
    fold(h, len1);
    fold(h, nodes1);
    fold(h, height1);
    for (u64 j = 0; j < sk.size(); j++) {
        v = t.get(view(sk[j]));
        fold(h, v ? 1 : 0);
        fold(h, v ? (u64)*v : 0);
    }
    fold_match(h, t.longest_prefix(view(repeat_byte(0x00, 255))));
    fold_match(h, t.longest_prefix(view(repeat_byte(0x00, 200))));
    fold_match(h, t.longest_prefix(view(repeat_byte(0xFF, 254))));
    std::vector<u8> zf = {0x00, 0x01};
    fold_match(h, t.longest_prefix(view(zf)));
    std::vector<u8> z = repeat_byte(0x00, 1);
    std::vector<u8> f = repeat_byte(0xFF, 1);
    fold(h, (u64)t.prefix_count(view(z)));
    fold(h, (u64)t.prefix_count(view(f)));
    fold(h, (u64)t.prefix_count(view(repeat_byte(0x00, 64))));
    fold(h, (u64)t.prefix_count(view(repeat_byte(0x00, 65))));
    c = (u64)t.prefix_values(view(z), out.data(), 8);
    fold(h, c);
    for (u64 x = 0; x < c; x++) fold(h, (u64)out[x]);
    c = (u64)t.prefix_values(view(f), out.data(), 8);
    fold(h, c);
    for (u64 x = 0; x < c; x++) fold(h, (u64)out[x]);
    for (u64 j = 0; j < sk.size(); j++) fold(h, t.insert(view(sk[j]), (i64)j) ? 1 : 0);
    for (u64 j = 0; j < sk.size(); j++) fold(h, t.remove(view(sk[j])) ? 1 : 0);
    for (u64 j = 0; j < sk.size(); j++) fold(h, t.remove(view(sk[j])) ? 1 : 0);
    u64 len2 = (u64)t.len();
    u64 nodes2 = (u64)t.node_count();
    u64 height2 = (u64)t.height();
    if (len2 != len || nodes2 != nodes0 || height2 != height0) {
        fail(case_name, n,
             "after inserting and removing again some keys, len() = " + std::to_string(len2) +
                 ", node_count() = " + std::to_string(nodes2) + ", height() = " +
                 std::to_string(height2) + ", but they were " + std::to_string(len) + ", " +
                 std::to_string(nodes0) + ", " + std::to_string(height0) +
                 " before (removal must merge nodes back)");
    }

    // The tree must copy the keys it keeps: the caller's buffer is reused.
    std::vector<u8> buf;
    append_key(buf, 1);
    buf.push_back('!');
    std::vector<u8> same = buf;
    fold(h, t.insert(view(buf), 77) ? 1 : 0);
    std::fill(buf.begin(), buf.end(), (u8)'x');
    v = t.get(view(same));
    if (!v || *v != 77) fail(case_name, n, "the tree does not keep its own copy of a key");
    fold(h, t.remove(view(same)) ? 1 : 0);

    fold(h, check_small_tree(case_name, n));
    return h;
}

struct Result {
    u64 ops, ns, checksum, verify;
};

// ------------------------------------------------------------------ cases

// insert: n inserts of the workload keys in random order into an empty tree,
// which splits edges as it grows.
static Result case_insert(const char* name, u64 n) {
    KeyList keys = workload_keys(n);
    std::vector<u64> order = permutation(n, 1);
    std::vector<i64> vals(n);
    for (u64 j = 0; j < n; j++) vals[j] = val_at(order[j]);
    RadixTree t;
    u64 acc = 0;
    u64 t0 = now_ns();
    for (u64 j = 0; j < n; j++) {
        acc += t.insert(keys[order[j]], vals[j]) ? 1 : 0;
    }
    u64 ns = now_ns() - t0;
    return {n, ns, acc, verify_full(name, n, t)};
}

// get_hit: n lookups of present keys, in random order.
static Result case_get_hit(const char* name, u64 n) {
    KeyList keys = workload_keys(n);
    RadixTree t;
    fill(t, keys);
    std::vector<u64> q(n);
    for (u64 j = 0; j < n; j++) q[j] = rnd(3, j) % n;
    u64 acc = 0;
    u64 t0 = now_ns();
    for (u64 j = 0; j < n; j++) {
        if (std::optional<i64> v = t.get(keys[q[j]])) acc += (u64)*v + 1;
    }
    u64 ns = now_ns() - t0;
    return {n, ns, acc, verify_full(name, n, t)};
}

// get_miss: n lookups of absent keys that share long prefixes with present
// ones, on a tree of n keys. For query j, with r = rnd(4, j) and i = r % n:
//   (r >> 32) % 3 == 0: key i followed by "/0" (extends a present key)
//   (r >> 32) % 3 == 1: key i with its last byte replaced by '.'
//   (r >> 32) % 3 == 2: key n + i (the same path as key i, another tail)
static Result case_get_miss(const char* name, u64 n) {
    KeyList keys = workload_keys(n);
    RadixTree t;
    fill(t, keys);
    KeyList q;
    for (u64 j = 0; j < n; j++) {
        u64 r = rnd(4, j);
        u64 i = r % n;
        u64 kind = (r >> 32) % 3;
        if (kind == 0) {
            append_key(q.bytes, i);
            q.bytes.push_back('/');
            q.bytes.push_back('0');
        } else if (kind == 1) {
            append_key(q.bytes, i);
            q.bytes.back() = '.';
        } else {
            append_key(q.bytes, n + i);
        }
        q.close();
    }
    u64 acc = 0;
    u64 t0 = now_ns();
    for (u64 j = 0; j < n; j++) {
        if (std::optional<i64> v = t.get(q[j])) acc += (u64)*v + 1;
    }
    u64 ns = now_ns() - t0;
    return {n, ns, acc, verify_full(name, n, t)};
}

// longest_prefix: n longest-prefix queries on a tree of n keys.
// Query j, with r = rnd(5, j), is workload key r % (2n) (present or absent)
// followed by, depending on (r >> 40) % 4: nothing; three more digits
// (100 + (r >> 48) % 900); '/' and two digits (10 + (r >> 48) % 90); or the
// bytes 0x00 0xFF.
static Result case_longest_prefix(const char* name, u64 n) {
    KeyList keys = workload_keys(n);
    RadixTree t;
    fill(t, keys);
    KeyList q;
    for (u64 j = 0; j < n; j++) {
        u64 r = rnd(5, j);
        append_key(q.bytes, r % (2 * n));
        u64 ext = (r >> 40) % 4;
        if (ext == 1) {
            append_decimal(q.bytes, 100 + (r >> 48) % 900);
        } else if (ext == 2) {
            q.bytes.push_back('/');
            append_decimal(q.bytes, 10 + (r >> 48) % 90);
        } else if (ext == 3) {
            q.bytes.push_back(0x00);
            q.bytes.push_back(0xFF);
        }
        q.close();
    }
    u64 acc = 0;
    u64 t0 = now_ns();
    for (u64 j = 0; j < n; j++) {
        if (std::optional<Match> m = t.longest_prefix(q[j])) {
            acc += (u64)m->value + ((u64)m->length << 40);
        }
    }
    u64 ns = now_ns() - t0;
    return {n, ns, acc, verify_full(name, n, t)};
}

// prefix_count: 4 passes of n counts on a tree of n keys. Prefix j, with
// r = rnd(6, j), is workload key r % n cut to (r >> 32) % (len + 1) bytes,
// so answers range from 1 key to the whole tree.
static Result case_prefix_count(const char* name, u64 n) {
    const u64 passes = 4;
    KeyList keys = workload_keys(n);
    RadixTree t;
    fill(t, keys);
    KeyList q;
    for (u64 j = 0; j < n; j++) {
        u64 r = rnd(6, j);
        append_key(q.bytes, r % n);
        u64 len = q.last_len();
        q.bytes.resize(q.off.back() + (r >> 32) % (len + 1));
        q.close();
    }
    u64 acc = 0;
    u64 t0 = now_ns();
    for (u64 pass = 0; pass < passes; pass++) {
        for (u64 j = 0; j < n; j++) {
            acc += (u64)t.prefix_count(q[j]);
        }
    }
    u64 ns = now_ns() - t0;
    return {passes * n, ns, acc, verify_full(name, n, t)};
}

// autocomplete: 2 passes of n prefix_values queries with limit 8 on a tree of
// n keys (the first 8 completions of a typed prefix). Prefix j, with
// r = rnd(7, j), is workload key r % n cut to 1 + (r >> 32) % len bytes.
static Result case_autocomplete(const char* name, u64 n) {
    const u64 passes = 2, limit = 8;
    KeyList keys = workload_keys(n);
    RadixTree t;
    fill(t, keys);
    KeyList q;
    for (u64 j = 0; j < n; j++) {
        u64 r = rnd(7, j);
        append_key(q.bytes, r % n);
        u64 len = q.last_len();
        q.bytes.resize(q.off.back() + 1 + (r >> 32) % len);
        q.close();
    }
    std::vector<i64> out(limit);
    u64 acc = 0;
    u64 t0 = now_ns();
    for (u64 pass = 0; pass < passes; pass++) {
        for (u64 j = 0; j < n; j++) {
            u64 c = (u64)t.prefix_values(q[j], out.data(), limit);
            acc += c;
            for (u64 x = 0; x < c; x++) acc += (u64)out[x] ^ x;
        }
    }
    u64 ns = now_ns() - t0;
    return {passes * n, ns, acc, verify_full(name, n, t)};
}

// scan: 8 passes that read every value of large subtrees in key order with
// prefix_values (no limit): the whole tree (prefix ""), each of the 16
// subtrees of a first segment, and each of the 384 subtrees of a first and
// second segment. A pass makes 401 calls and reads about 2.75n values.
static Result case_scan(const char* name, u64 n) {
    const u64 passes = 8;
    KeyList keys = workload_keys(n);
    RadixTree t;
    fill(t, keys);
    KeyList q;
    q.close();  // the empty prefix
    for (u64 d0 = 0; d0 < 16; d0++) {
        u64 bin = (d0 == 3 || d0 == 14) ? 1 : 0;
        append_bytes(q.bytes, SEG[bin][0][d0]);
        q.close();
    }
    for (u64 d0 = 0; d0 < 16; d0++) {
        u64 bin = (d0 == 3 || d0 == 14) ? 1 : 0;
        if (d0 % 4 == 0) continue;  // keys of this group have no second segment
        for (u64 d1 = 0; d1 < 32; d1++) {
            append_bytes(q.bytes, SEG[bin][0][d0]);
            q.bytes.push_back('/');
            append_bytes(q.bytes, SEG[bin][1][d1]);
            q.close();
        }
    }
    u64 count = q.count();
    std::vector<i64> out(n);
    u64 acc = 0;
    u64 t0 = now_ns();
    for (u64 pass = 0; pass < passes; pass++) {
        for (u64 j = 0; j < count; j++) {
            u64 c = (u64)t.prefix_values(q[j], out.data(), n);
            acc += c;
            for (u64 x = 0; x < c; x++) acc += (u64)out[x] ^ x;
        }
    }
    u64 ns = now_ns() - t0;
    return {passes * count, ns, acc, verify_full(name, n, t)};
}

// remove: n removes that take all n keys out of a tree in random order,
// merging nodes all the way back to an empty tree, which must still be
// usable.
static Result case_remove(const char* name, u64 n) {
    KeyList keys = workload_keys(n);
    std::vector<u64> order = permutation(n, 8);
    RadixTree t;
    fill(t, keys);
    u64 acc = 0;
    u64 t0 = now_ns();
    for (u64 j = 0; j < n; j++) {
        acc += t.remove(keys[order[j]]) ? 1 : 0;
    }
    u64 ns = now_ns() - t0;

    u64 h = verify_full(name, n, t);
    u64 again = std::min<u64>(n, 100);  // an emptied tree must be usable again
    for (u64 i = 0; i < again; i++) fold(h, t.insert(keys[i], val_at(i)) ? 1 : 0);
    fold(h, verify_full(name, n, t));
    return {n, ns, acc, h};
}

enum : u8 {
    OP_GET = 0,
    OP_LONGEST = 1,
    OP_COUNT = 2,
    OP_VALUES = 3,
    OP_INSERT = 4,
    OP_REMOVE = 5
};

// mixed: a read-heavy stream of n operations on a tree that starts with n
// keys, over a domain of the 2n workload keys 0 .. 2n-1, where op j has
// r = rnd(9, j), p = r % 100 and key k = (r >> 8) % (2n):
//   p < 60  get(key k)
//   p < 70  longest_prefix(key k + '/' + two digits 10 + (r >> 48) % 90)
//   p < 75  prefix_count(key k without its last byte)
//   p < 80  prefix_values(key k without its last byte, limit 4)
//   p < 90  insert(key k, value (i64)mix64(r))
//   else    remove(key k)
static Result case_mixed(const char* name, u64 n) {
    const u64 limit = 4;
    u64 domain = 2 * n;
    u64 count = n;
    KeyList keys = workload_keys(domain);
    RadixTree t;
    for (u64 i = 0; i < n; i++) t.insert(keys[i], val_at(i));
    std::vector<u8> op(count);
    std::vector<u64> a(count);
    std::vector<i64> b(count);
    KeyList q;  // the derived keys of longest_prefix, prefix_count and prefix_values
    for (u64 j = 0; j < count; j++) {
        u64 r = rnd(9, j);
        u64 p = r % 100;
        u64 k = (r >> 8) % domain;
        a[j] = k;
        b[j] = 0;
        if (p < 60) {
            op[j] = OP_GET;
        } else if (p < 80) {
            op[j] = p < 70 ? OP_LONGEST : p < 75 ? OP_COUNT : OP_VALUES;
            append_key(q.bytes, k);
            if (p < 70) {
                q.bytes.push_back('/');
                append_decimal(q.bytes, 10 + (r >> 48) % 90);
            } else {
                q.bytes.pop_back();
            }
            q.close();
            a[j] = q.count() - 1;  // index into q
        } else if (p < 90) {
            op[j] = OP_INSERT;
            b[j] = (i64)mix64(r);
        } else {
            op[j] = OP_REMOVE;
        }
    }
    std::vector<i64> out(limit);
    u64 acc = 0;
    u64 t0 = now_ns();
    for (u64 j = 0; j < count; j++) {
        switch (op[j]) {
            case OP_GET:
                if (std::optional<i64> v = t.get(keys[a[j]])) acc += (u64)*v + 1;
                break;
            case OP_LONGEST:
                if (std::optional<Match> m = t.longest_prefix(q[a[j]])) {
                    acc += (u64)m->value + ((u64)m->length << 40);
                }
                break;
            case OP_COUNT:
                acc += (u64)t.prefix_count(q[a[j]]);
                break;
            case OP_VALUES: {
                u64 c = (u64)t.prefix_values(q[a[j]], out.data(), limit);
                acc += c;
                for (u64 x = 0; x < c; x++) acc += (u64)out[x] ^ x;
                break;
            }
            case OP_INSERT:
                acc += t.insert(keys[a[j]], b[j]) ? 1 : 0;
                break;
            default:
                acc += t.remove(keys[a[j]]) ? 1 : 0;
        }
    }
    u64 ns = now_ns() - t0;
    return {count, ns, acc, verify_full(name, n, t)};
}

// churn: 3n inserts and removes on a small tree that stays inside the CPU
// caches. The domain is the workload keys 0 .. D-1 with D = 2 * min(n, 16384);
// the tree starts with keys 0 .. D/2 - 1. Op j, with r = rnd(10, j), works on
// key (r >> 1) % D: an insert with value (i64)mix64(r) if r is odd, else a
// remove. Inserts of absent keys split edges, removes merge nodes again.
static Result case_churn(const char* name, u64 n) {
    u64 domain = 2 * std::min<u64>(n, 16384);
    u64 count = 3 * n;
    KeyList keys = workload_keys(domain);
    RadixTree t;
    for (u64 i = 0; i < domain / 2; i++) t.insert(keys[i], val_at(i));
    std::vector<u8> op(count);
    std::vector<u64> a(count);
    std::vector<i64> b(count);
    for (u64 j = 0; j < count; j++) {
        u64 r = rnd(10, j);
        a[j] = (r >> 1) % domain;
        if (r & 1) {
            op[j] = OP_INSERT;
            b[j] = (i64)mix64(r);
        } else {
            op[j] = OP_REMOVE;
            b[j] = 0;
        }
    }
    u64 acc = 0;
    u64 t0 = now_ns();
    for (u64 j = 0; j < count; j++) {
        if (op[j] == OP_INSERT) {
            acc += t.insert(keys[a[j]], b[j]) ? 1 : 0;
        } else {
            acc += t.remove(keys[a[j]]) ? 1 : 0;
        }
    }
    u64 ns = now_ns() - t0;
    return {count, ns, acc, verify_full(name, n, t)};
}

// ------------------------------------------------------------------- main

static const char* CASES[] = {
    "insert",       "get_hit", "get_miss", "longest_prefix", "prefix_count",
    "autocomplete", "scan",    "remove",   "mixed",          "churn",
};

static Result run_case(const char* name, u64 n) {
    std::string c = name;
    if (c == "insert") return case_insert(name, n);
    if (c == "get_hit") return case_get_hit(name, n);
    if (c == "get_miss") return case_get_miss(name, n);
    if (c == "longest_prefix") return case_longest_prefix(name, n);
    if (c == "prefix_count") return case_prefix_count(name, n);
    if (c == "autocomplete") return case_autocomplete(name, n);
    if (c == "scan") return case_scan(name, n);
    if (c == "remove") return case_remove(name, n);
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
    make_segments();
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
