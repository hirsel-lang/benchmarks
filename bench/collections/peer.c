/* The ring, LRU, interner and bitset traces of hirsel/traces/main.hirsel in plain
 * C, and the memory the C solutions of data-structures hold for the other three. */
#define _GNU_SOURCE
#include <inttypes.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#include "dlist.h"
#include "heap.h"
#include "radix.h"

#define NONE UINT64_MAX

typedef struct { uint64_t ops, ns, checksum; } outcome;

static uint64_t mix64(uint64_t x) {
    x += 0x9E3779B97F4A7C15u;
    x = (x ^ (x >> 30)) * 0xBF58476D1CE4E5B9u;
    x = (x ^ (x >> 27)) * 0x94D049BB133111EBu;
    return x ^ (x >> 31);
}

static const uint64_t FOLD_INIT = 0xCBF29CE484222325u;
static uint64_t fold(uint64_t h, uint64_t x) { return (h ^ x) * 0x100000001B3u; }

static uint64_t now(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (uint64_t)t.tv_sec * 1000000000u + (uint64_t)t.tv_nsec;
}

static void *must(void *p) {
    if (!p) abort();
    return p;
}

static uint64_t *randoms(uint64_t salt, uint64_t n) {
    uint64_t *out = must(malloc(n * 8));
    for (uint64_t i = 0; i < n; i++) out[i] = mix64(mix64(salt) + i);
    return out;
}

/* ring */

typedef struct { uint64_t *slots, cap, head, count; } ring;

static ring ring_new(uint64_t cap) { return (ring){must(malloc(cap * 8)), cap, 0, 0}; }
static uint64_t ring_at(const ring *r, uint64_t i) {
    uint64_t at = r->head + i;
    return at >= r->cap ? at - r->cap : at;
}
static bool ring_push_back(ring *r, uint64_t x) {
    if (r->count == r->cap) return false;
    r->slots[ring_at(r, r->count++)] = x;
    return true;
}
static bool ring_push_front(ring *r, uint64_t x) {
    if (r->count == r->cap) return false;
    r->head = ring_at(r, r->cap - 1);
    r->slots[r->head] = x;
    r->count++;
    return true;
}
static bool ring_push_overwrite(ring *r, uint64_t x, uint64_t *old) {
    if (ring_push_back(r, x)) return false;
    *old = r->slots[r->head];
    r->slots[r->head] = x;
    r->head = ring_at(r, 1);
    return true;
}
static bool ring_pop_front(ring *r, uint64_t *x) {
    if (!r->count) return false;
    *x = r->slots[r->head];
    r->head = ring_at(r, 1);
    r->count--;
    return true;
}
static bool ring_pop_back(ring *r, uint64_t *x) {
    if (!r->count) return false;
    *x = r->slots[ring_at(r, --r->count)];
    return true;
}
static uint64_t ring_fold(uint64_t h, const ring *r) {
    for (uint64_t i = 0; i < r->count; i++) h = fold(h, r->slots[ring_at(r, i)]);
    return h;
}

static outcome ring_window(uint64_t n) {
    uint64_t *xs = randoms(1, n), sum = 0, h = 0, old;
    ring r = ring_new(1000);
    uint64_t t0 = now();
    for (uint64_t i = 0; i < n; i++) {
        sum += xs[i];
        if (ring_push_overwrite(&r, xs[i], &old)) sum -= old;
        h ^= sum;
    }
    uint64_t ns = now() - t0;
    return (outcome){n, ns, ring_fold(fold(FOLD_INIT, h), &r)};
}

static outcome ring_bursts(uint64_t n) {
    uint64_t bursts = n / 600, *xs = randoms(2, bursts);
    uint64_t h = 0, refused = 0, empty = 0, ops = 0, v;
    ring r = ring_new(1000);
    uint64_t t0 = now();
    for (uint64_t b = 0; b < bursts; b++) {
        uint64_t x = xs[b], pushes = x % 1200, pops = (x >> 16) % 1200;
        bool at_back = (x >> 40) % 4 != 0;
        for (uint64_t i = 0; i < pushes; i++)
            if (!(at_back ? ring_push_back(&r, x + i) : ring_push_front(&r, x + i))) refused++;
        for (uint64_t i = 0; i < pops; i++) {
            if (at_back ? ring_pop_front(&r, &v) : ring_pop_back(&r, &v)) h = (h + v) ^ (h >> 7);
            else empty++;
        }
        ops += pushes + pops;
    }
    uint64_t ns = now() - t0;
    return (outcome){ops, ns, ring_fold(fold(fold(fold(FOLD_INIT, h), refused), empty), &r)};
}

static outcome ring_index(uint64_t n) {
    uint64_t *xs = randoms(3, 1 << 20), h = 0, old;
    ring r = ring_new(1000);
    for (uint64_t i = 0; i < 1500; i++) ring_push_overwrite(&r, mix64(i), &old);
    uint64_t t0 = now();
    for (uint64_t i = 0; i < n; i++) {
        uint64_t at = (xs[i % (1 << 20)] + i) % 1024;
        if (at < r.count) h += r.slots[ring_at(&r, at)] ^ i;
    }
    return (outcome){n, now() - t0, fold(FOLD_INIT, h)};
}

/* A growing hash table of slot numbers with linear probing and backward-shift
 * deletion, at most 7/8 full. The caller compares keys. */

typedef struct { uint64_t hash, slot; } cell;
typedef struct { cell *cells; uint64_t mask, used; } table;

static void table_grow(table *t) {
    uint64_t old = t->cells ? t->mask + 1 : 0, size = old ? old * 2 : 16;
    cell *was = t->cells;
    t->cells = must(malloc(size * sizeof(cell)));
    for (uint64_t i = 0; i < size; i++) t->cells[i].slot = NONE;
    t->mask = size - 1;
    for (uint64_t i = 0; i < old; i++) {
        if (was[i].slot == NONE) continue;
        uint64_t at = was[i].hash & t->mask;
        while (t->cells[at].slot != NONE) at = (at + 1) & t->mask;
        t->cells[at] = was[i];
    }
    free(was);
}
static void table_add(table *t, uint64_t hash, uint64_t slot) {
    if (!t->cells || (t->used + 1) * 8 > (t->mask + 1) * 7) table_grow(t);
    uint64_t at = hash & t->mask;
    while (t->cells[at].slot != NONE) at = (at + 1) & t->mask;
    t->cells[at] = (cell){hash, slot};
    t->used++;
}
static void table_drop(table *t, uint64_t hash, uint64_t slot) {
    uint64_t at = hash & t->mask;
    while (t->cells[at].slot != slot) at = (at + 1) & t->mask;
    for (uint64_t next = (at + 1) & t->mask; t->cells[next].slot != NONE; next = (next + 1) & t->mask) {
        uint64_t home = t->cells[next].hash & t->mask;
        if (((next - home) & t->mask) >= ((next - at) & t->mask)) {
            t->cells[at] = t->cells[next];
            at = next;
        }
    }
    t->cells[at].slot = NONE;
    t->used--;
}

/* LRU */

typedef struct { uint64_t key, value, prev, next; } entry;
typedef struct { table index; entry *entries; uint64_t cap, len, room, head, tail; } lru;

static lru lru_new(uint64_t cap) { return (lru){.cap = cap, .head = NONE, .tail = NONE}; }
static uint64_t lru_find(const lru *c, uint64_t key) {
    if (!c->index.cells) return NONE;
    uint64_t hash = mix64(key);
    for (uint64_t at = hash & c->index.mask;; at = (at + 1) & c->index.mask) {
        cell x = c->index.cells[at];
        if (x.slot == NONE || (x.hash == hash && c->entries[x.slot].key == key)) return x.slot;
    }
}
static void lru_detach(lru *c, uint64_t i) {
    entry e = c->entries[i];
    if (e.prev == NONE) c->head = e.next; else c->entries[e.prev].next = e.next;
    if (e.next == NONE) c->tail = e.prev; else c->entries[e.next].prev = e.prev;
}
static void lru_front(lru *c, uint64_t i) {
    c->entries[i].prev = NONE;
    c->entries[i].next = c->head;
    if (c->head == NONE) c->tail = i; else c->entries[c->head].prev = i;
    c->head = i;
}
static bool lru_get(lru *c, uint64_t key, uint64_t *value) {
    uint64_t i = lru_find(c, key);
    if (i == NONE) return false;
    if (i != c->head) {
        lru_detach(c, i);
        lru_front(c, i);
    }
    *value = c->entries[i].value;
    return true;
}
/* True when another entry was evicted. */
static bool lru_put(lru *c, uint64_t key, uint64_t value, uint64_t *old_key, uint64_t *old_value) {
    uint64_t i = lru_find(c, key);
    if (i != NONE) {
        c->entries[i].value = value;
        if (i != c->head) {
            lru_detach(c, i);
            lru_front(c, i);
        }
        return false;
    }
    bool full = c->len == c->cap;
    if (full) {
        i = c->tail;
        lru_detach(c, i);
        *old_key = c->entries[i].key;
        *old_value = c->entries[i].value;
        table_drop(&c->index, mix64(*old_key), i);
    } else {
        if (c->len == c->room) {
            c->room = c->room ? c->room * 2 : 16;
            c->entries = must(realloc(c->entries, c->room * sizeof(entry)));
        }
        i = c->len++;
    }
    c->entries[i].key = key;
    c->entries[i].value = value;
    lru_front(c, i);
    table_add(&c->index, mix64(key), i);
    return full;
}
static uint64_t lru_fold(uint64_t h, const lru *c) {
    h = fold(h, c->len);
    for (uint64_t i = c->head; i != NONE; i = c->entries[i].next)
        h = fold(fold(h, c->entries[i].key), c->entries[i].value);
    return h;
}

static outcome lru_cache(uint64_t n) {
    uint64_t cap = n / 32, *keys = randoms(4, n), h = 0, hits = 0, ok, ov, v;
    for (uint64_t i = 0; i < n; i++) {
        uint64_t u = (keys[i] >> 32) * (cap * 4) >> 32;
        keys[i] = mix64(u * ((keys[i] & 0xffffffff) >> 2) >> 30);
    }
    lru c = lru_new(cap);
    uint64_t t0 = now();
    for (uint64_t i = 0; i < n; i++) {
        if (lru_get(&c, keys[i], &v)) {
            hits++;
            h += v ^ i;
        } else if (lru_put(&c, keys[i], i, &ok, &ov)) {
            h += ok ^ ov;
        }
    }
    uint64_t ns = now() - t0;
    return (outcome){n, ns, lru_fold(fold(fold(FOLD_INIT, h), hits), &c)};
}

static outcome lru_evict(uint64_t n) {
    uint64_t h = 0, ok, ov;
    lru c = lru_new(n / 32);
    uint64_t t0 = now();
    for (uint64_t i = 0; i < n; i++)
        if (lru_put(&c, mix64(i), i, &ok, &ov)) h += ok ^ ov;
    uint64_t ns = now() - t0;
    return (outcome){n, ns, lru_fold(fold(FOLD_INIT, h), &c)};
}

/* interner: strings back to back in one buffer */

typedef struct { const char *at; uint64_t len; } text;
typedef struct {
    table index;
    char *bytes;
    uint64_t *ends, len, room, used, size;
} interner;

static uint64_t text_hash(text s) {
    uint64_t h = s.len, w;
    const char *p = s.at;
    uint64_t left = s.len;
    for (; left >= 8; left -= 8, p += 8) {
        memcpy(&w, p, 8);
        h = mix64(h ^ w);
    }
    w = 0;
    memcpy(&w, p, left);
    return mix64(h ^ w);
}
static text intern_resolve(const interner *t, uint64_t id) {
    uint64_t from = id ? t->ends[id - 1] : 0;
    return (text){t->bytes + from, t->ends[id] - from};
}
static uint64_t intern_find(const interner *t, text s, uint64_t hash) {
    if (!t->index.cells) return NONE;
    for (uint64_t at = hash & t->index.mask;; at = (at + 1) & t->index.mask) {
        cell x = t->index.cells[at];
        if (x.slot == NONE) return NONE;
        if (x.hash != hash) continue;
        text have = intern_resolve(t, x.slot);
        if (have.len == s.len && !memcmp(have.at, s.at, s.len)) return x.slot;
    }
}
static uint64_t intern(interner *t, text s) {
    uint64_t hash = text_hash(s), id = intern_find(t, s, hash);
    if (id != NONE) return id;
    while (t->used + s.len > t->size) {
        t->size = t->size ? t->size * 2 : 256;
        t->bytes = must(realloc(t->bytes, t->size));
    }
    if (t->len == t->room) {
        t->room = t->room ? t->room * 2 : 16;
        t->ends = must(realloc(t->ends, t->room * 8));
    }
    memcpy(t->bytes + t->used, s.at, s.len);
    t->used += s.len;
    t->ends[t->len] = t->used;
    table_add(&t->index, hash, t->len);
    return t->len++;
}
static uint64_t token(char *out, uint64_t k) {
    return (uint64_t)sprintf(out, "symbol/%" PRIx64, mix64(k) >> (k % 40));
}
/* One allocation per token, as a list of owned strings has. */
static text *tokens(uint64_t n, uint64_t distinct) {
    uint64_t *xs = randoms(5, n);
    text *out = must(malloc(n * sizeof(text)));
    char buf[64];
    for (uint64_t i = 0; i < n; i++) {
        uint64_t len = token(buf, xs[i] % distinct);
        out[i] = (text){memcpy(must(malloc(len)), buf, len), len};
    }
    free(xs);
    return out;
}
static uint64_t intern_fold(uint64_t h, const interner *t) {
    h = fold(h, t->len);
    for (uint64_t i = 0; i < t->len; i++) {
        text s = intern_resolve(t, i);
        for (uint64_t j = 0; j < s.len; j++) h = fold(h, (unsigned char)s.at[j]);
        h = fold(h, 256);
    }
    return h;
}

static outcome intern_build(uint64_t n) {
    text *words = tokens(n, n / 4);
    interner t = {0};
    uint64_t h = 0, t0 = now();
    for (uint64_t i = 0; i < n; i++) h = (h ^ intern(&t, words[i])) + (h << 3);
    uint64_t ns = now() - t0;
    return (outcome){n, ns, intern_fold(fold(FOLD_INIT, h), &t)};
}

static outcome intern_lookup(uint64_t n) {
    text *words = tokens(n, n / 3);
    interner t = {0};
    char buf[64];
    for (uint64_t i = 0; i < n / 4; i++) intern(&t, (text){buf, token(buf, i)});
    uint64_t h = 0, t0 = now();
    for (uint64_t i = 0; i < n; i++) {
        uint64_t id = intern_find(&t, words[i], text_hash(words[i]));
        if (id == NONE) continue;
        h = (h ^ id) + (h << 3);
        h += intern_resolve(&t, id).len;
    }
    uint64_t ns = now() - t0;
    return (outcome){n, ns, intern_fold(fold(FOLD_INIT, h), &t)};
}

/* bitset */

typedef struct { uint64_t *words, bits; } bitset;

static uint64_t words_for(uint64_t bits) { return (bits + 63) / 64; }
static bitset bits_new(uint64_t bits) { return (bitset){must(calloc(words_for(bits), 8)), bits}; }
static void bits_check(const bitset *s, uint64_t i) { if (i >= s->bits) abort(); }
static void bits_set(bitset *s, uint64_t i) { bits_check(s, i); s->words[i / 64] |= 1ull << (i % 64); }
static uint64_t bits_count(const bitset *s) {
    uint64_t total = 0;
    for (uint64_t i = 0; i < words_for(s->bits); i++) total += (uint64_t)__builtin_popcountll(s->words[i]);
    return total;
}
static uint64_t bits_next(const bitset *s, uint64_t from) {
    if (from >= s->bits) return NONE;
    uint64_t at = from / 64, w = s->words[at] & (~0ull << (from % 64));
    while (!w) {
        if (++at == words_for(s->bits)) return NONE;
        w = s->words[at];
    }
    return at * 64 + (uint64_t)__builtin_ctzll(w);
}
static bitset bits_from(uint64_t salt, uint64_t bits, uint64_t count) {
    uint64_t *xs = randoms(salt, count);
    bitset s = bits_new(bits);
    for (uint64_t i = 0; i < count; i++) bits_set(&s, xs[i] % bits);
    free(xs);
    return s;
}

static outcome bitset_random(uint64_t n) {
    uint64_t bits = (1 << 25) - 7, *xs = randoms(6, n), h = 0;
    bitset s = bits_new(bits);
    uint64_t t0 = now();
    for (uint64_t i = 0; i < n; i++) {
        uint64_t x = xs[i], at = (x >> 8) % bits, op = x % 8, bit = 1ull << (at % 64);
        bits_check(&s, at);
        if (op < 3) s.words[at / 64] |= bit;
        else if (op < 4) s.words[at / 64] &= ~bit;
        else if (op < 5) s.words[at / 64] ^= bit;
        else if (s.words[at / 64] & bit) h += x;
    }
    uint64_t ns = now() - t0, check = fold(fold(FOLD_INIT, h), bits_count(&s));
    for (uint64_t i = bits_next(&s, 0); i != NONE; i = bits_next(&s, i + 1)) check = fold(check, i);
    return (outcome){n, ns, check};
}

static outcome bitset_walk(uint64_t n) {
    uint64_t bits = 1 << 20, h = 0, ops = 0;
    bitset sparse = bits_from(7, bits, bits / 500), dense = bits_from(8, bits, bits);
    uint64_t t0 = now();
    while (ops < n) {
        for (uint64_t i = bits_next(&sparse, 0); i != NONE; i = bits_next(&sparse, i + 1)) h += i ^ ops++;
        for (uint64_t i = bits_next(&dense, 0); i != NONE; i = bits_next(&dense, i + 1)) h += i ^ ops++;
    }
    return (outcome){ops, now() - t0, fold(FOLD_INIT, h)};
}

#define COMBINE(name, expr)                                                  \
    static bitset name(const bitset *x, const bitset *y) {                   \
        bitset out = {must(malloc(words_for(x->bits) * 8)), x->bits};        \
        for (uint64_t i = 0; i < words_for(x->bits); i++) {                  \
            uint64_t a = x->words[i], b = y->words[i];                       \
            out.words[i] = (expr);                                           \
        }                                                                    \
        return out;                                                          \
    }
COMBINE(bits_or, a | b)
COMBINE(bits_and, a & b)
COMBINE(bits_xor, a ^ b)
COMBINE(bits_minus, a & ~b)

static outcome bitset_algebra(uint64_t n) {
    uint64_t bits = (1 << 20) - 13, words = words_for(bits), h = 0;
    bitset a = bits_from(9, bits, bits / 2), b = bits_from(10, bits, bits / 2);
    uint64_t rounds = n / (words * 8);
    if (!rounds) rounds = 1;
    uint64_t t0 = now();
    for (uint64_t i = 0; i < rounds; i++) {
        uint64_t at = i * 4099 % bits;
        b.words[at / 64] ^= 1ull << (at % 64);
        bitset either = bits_or(&a, &b), both = bits_and(&a, &b), one = bits_xor(&a, &b);
        bitset left = bits_minus(&either, &b);
        h = fold(h, bits_count(&both));
        h = fold(h, bits_count(&one));
        bool subset = true, disjoint = true;
        for (uint64_t j = 0; subset && j < words; j++) subset = !(left.words[j] & ~a.words[j]);
        for (uint64_t j = 0; disjoint && j < words; j++) disjoint = !(left.words[j] & b.words[j]);
        h += subset + 2 * disjoint;
        free(either.words);
        free(both.words);
        free(one.words);
        free(left.words);
    }
    uint64_t ns = now() - t0;
    return (outcome){rounds * words * 8, ns, fold(FOLD_INIT, h)};
}

/* memory held by the structures timed through the data-structures drivers */

static outcome hold_heap(uint64_t n) {
    heap *q = heap_new();
    int64_t k = 0, v;
    for (uint64_t i = 0; i < n; i++) heap_push(q, (int64_t)mix64(i), (int64_t)i);
    heap_peek(q, &k, &v);
    return (outcome){heap_len(q), 0, (uint64_t)k};
}
static outcome hold_dlist(uint64_t n) {
    dlist *l = dlist_new();
    for (uint64_t i = 0; i < n; i++) dlist_push_back(l, (int64_t)mix64(i));
    return (outcome){dlist_len(l), 0, (uint64_t)dlist_get(l, dlist_back(l))};
}
static outcome hold_radix(uint64_t n) {
    radix *t = radix_new();
    uint64_t h = 0;
    char key[64];
    for (uint64_t i = 0; i < n; i++) {
        uint64_t x = mix64(i);
        size_t len = (size_t)sprintf(key, "usr/share/%03" PRIu64 "/%" PRIx64, x % 1000, x >> 34), match;
        int64_t v;
        radix_insert(t, (const uint8_t *)key, len, (int64_t)i);
        if (radix_longest_prefix(t, (const uint8_t *)key, len, &match, &v)) h += match;
    }
    return (outcome){radix_len(t), 0, h};
}

int main(int argc, char **argv) {
    static const struct { const char *name; outcome (*run)(uint64_t); } cases[] = {
        {"ring_window", ring_window},     {"ring_bursts", ring_bursts},
        {"ring_index", ring_index},       {"lru_cache", lru_cache},
        {"lru_evict", lru_evict},         {"intern_build", intern_build},
        {"intern_lookup", intern_lookup}, {"bitset_random", bitset_random},
        {"bitset_walk", bitset_walk},     {"bitset_algebra", bitset_algebra},
        {"hold_heap", hold_heap},         {"hold_dlist", hold_dlist},
        {"hold_radix", hold_radix},
    };
    uint64_t n = argc == 3 ? strtoull(argv[2], NULL, 10) : 0;
    for (size_t i = 0; n >= 1000000 && i < sizeof cases / sizeof *cases; i++) {
        if (strcmp(cases[i].name, argv[1])) continue;
        outcome r = cases[i].run(n);
        printf("{\"case\":\"%s\",\"n\":%" PRIu64 ",\"ops\":%" PRIu64 ",\"ns\":%" PRIu64
               ",\"checksum\":\"%" PRIu64 "\"}\n", argv[1], n, r.ops, r.ns, r.checksum);
        return 0;
    }
    fprintf(stderr, "usage: peer <case> <n>, n at least 1000000\n");
    return 2;
}
