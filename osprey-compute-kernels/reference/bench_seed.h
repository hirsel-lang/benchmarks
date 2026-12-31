#ifndef BENCH_SEED_H
#define BENCH_SEED_H

#include <stdint.h>

#define BENCH_SEED 1

static inline int64_t r1(int64_t x) {
    return (x * 16807) % 2147483647;
}

static inline int64_t hash_at(int64_t seed, int64_t i) {
    return r1(r1(seed + i));
}

#endif
