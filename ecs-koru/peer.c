#define _POSIX_C_SOURCE 200809L
#include <assert.h>
#include <inttypes.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

enum { N = 10000, WARM = 100, FRAMES = 1000 };
typedef struct {
    int64_t sum;
    uint64_t work, elapsed;
} Sample;

static uint64_t now(void) {
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC, &t)) abort();
    return (uint64_t)t.tv_sec * 1000000000 + t.tv_nsec;
}

static void *reserve(size_t n, size_t width) {
    void *p = malloc(n * width);
    if (!p) abort();
    return p;
}

// Compile the same scalar kernels twice. Checksums are always computed after
// the clock stops, reading back every updated element in its native width.
#define REAL float
#define INT int32_t
#define FN(x) x##_32
#include "width.inc"
#undef FN
#undef INT
#undef REAL
#define REAL double
#define INT int64_t
#define FN(x) x##_64
#include "width.inc"
#undef FN
#undef INT
#undef REAL

enum Schedule { SWEEPS, STRIPE, FUSED };

static uint64_t sweep(double *restrict x, const double *restrict vx, size_t frames) {
    uint64_t visits = 0;
    for (size_t t = 0; t < frames; ++t) {
        for (size_t i = 0; i < N; ++i) {
            x[i] += vx[i];
            ++visits;
        }
    }
    return visits;
}

static uint64_t scheduled(double **p, const double *vx, enum Schedule mode,
                          size_t rules, size_t frames) {
    uint64_t work = 0;
    if (mode == STRIPE) {
        for (size_t t = 0; t < frames; ++t)
            for (size_t j = 0; j < rules; ++j)
                work += sweep(p[j], vx, 1);
    } else if (mode == SWEEPS || rules == 1) {
        for (size_t j = 0; j < rules; ++j)
            work += sweep(p[j], vx, frames);
    } else {
        for (size_t t = 0; t < frames; ++t) {
            for (size_t i = 0; i < N; ++i) {
                double x = vx[i];
                p[0][i] += x;
                p[1][i] += x;
                work += 2;
                if (rules >= 4) {
                    p[2][i] += x;
                    p[3][i] += x;
                    work += 2;
                }
                if (rules == 8) {
                    p[4][i] += x;
                    p[5][i] += x;
                    p[6][i] += x;
                    p[7][i] += x;
                    work += 4;
                }
            }
        }
    }
    return work;
}

static Sample fusion(enum Schedule mode, size_t rules) {
    double *p[8], *vx = reserve(N, sizeof(*vx));
    for (size_t i = 0; i < N; ++i) vx[i] = 1;
    for (size_t j = 0; j < 8; ++j) {
        p[j] = reserve(N, sizeof(double));
        for (size_t i = 0; i < N; ++i) p[j][i] = 0;
    }
    scheduled(p, vx, mode, rules, WARM + (mode == STRIPE));
    uint64_t start = now();
    uint64_t work = scheduled(p, vx, mode, rules, FRAMES);
    uint64_t ns = now() - start;
    int64_t sum = 0;
    for (size_t j = 0; j < 8; ++j) {
        for (size_t i = 0; i < N; ++i) {
            assert(p[j][i] == (j < rules ? WARM + FRAMES + (mode == STRIPE) : 0));
            sum += (int64_t)p[j][i];
        }
        free(p[j]);
    }
    free(vx);
    return (Sample){sum, work, ns};
}

typedef struct { float x, y, z, vx, vy, vz; } Particle;

static Sample particles(void) {
    const size_t n = 4 * N;
    Particle *p = reserve(n, sizeof(*p));
    for (size_t i = 0; i < n; ++i)
        p[i] = (Particle){0, 0, 0, 1 + i % 4, 2, 3};
    uint64_t work = 0, start = 0;
    for (size_t t = 0; t < WARM + FRAMES; ++t) {
        if (t == WARM) { start = now(); work = 0; }
        for (size_t i = 0; i < n; ++i) {
            p[i].x += p[i].vx;
            p[i].y += p[i].vy;
            p[i].z += p[i].vz;
            work += 3;
        }
    }
    uint64_t ns = now() - start;
    int64_t sum = 0;
    for (size_t i = 0; i < n; ++i) {
        assert(p[i].x == (1 + i % 4) * (WARM + FRAMES));
        assert(p[i].y == 2 * (WARM + FRAMES) && p[i].z == 3 * (WARM + FRAMES));
        sum += (int64_t)(p[i].x + p[i].y + p[i].z);
    }
    free(p);
    return (Sample){sum, work, ns};
}

static Sample sparse(bool indexed) {
    float x[N] = {0};
    uint8_t mask[N];
    size_t index[N], count = 0;
    for (size_t i = 0; i < N; ++i) {
        mask[i] = (i * 7919 + 173) % N < N / 10;
        if (mask[i]) index[count++] = i;
    }
    uint64_t work = 0, start = 0;
    for (size_t t = 0; t < WARM + FRAMES; ++t) {
        if (t == WARM) { start = now(); work = 0; }
        if (indexed) {
            for (size_t k = 0; k < count; ++k) {
                x[index[k]] += 1;
                ++work;
            }
        } else {
            for (size_t i = 0; i < N; ++i) {
                if (mask[i]) {
                    x[i] += 1;
                    ++work;
                }
            }
        }
    }
    uint64_t ns = now() - start;
    int64_t sum = 0;
    for (size_t i = 0; i < N; ++i) {
        assert(x[i] == mask[i] * (WARM + FRAMES));
        sum += (int64_t)x[i];
    }
    return (Sample){sum, work, ns};
}

static Sample churn(void) {
    size_t ids[N], slot[2 * N];
    uint64_t values[N], removed = 0, work = 0, start = 0;
    for (size_t i = 0; i < N; ++i) {
        ids[i] = slot[i] = i;
        slot[i + N] = N;
        values[i] = i + 1;
    }
    for (size_t t = 0; t < WARM + FRAMES; ++t) {
        if (t == WARM) { start = now(); work = removed = 0; }
        size_t from = (t % 2) * N, to = N - from;
        for (size_t i = 0; i < N; ++i) {
            size_t old = from + i, pos = slot[old], next = to + i;
            removed += values[pos];
            if (pos != N - 1) {
                ids[pos] = ids[N - 1];
                slot[ids[pos]] = pos;
                values[pos] = values[N - 1];
            }
            slot[old] = N;
            ++work;
            ids[N - 1] = next;
            slot[next] = N - 1;
            values[N - 1] = next + 1;
            ++work;
        }
    }
    uint64_t ns = now() - start;
    int64_t sum = (int64_t)removed;
    for (size_t i = 0; i < N; ++i) {
        size_t pos = slot[i];
        assert(pos < N && ids[pos] == i && values[pos] == i + 1 && slot[N+i] == N);
        sum += (int64_t)values[pos];
    }
    return (Sample){sum, work, ns};
}

static Sample run(const char *id) {
    if (!strcmp(id, "simple-iter-f32")) return integrate_32(N, false, false);
    if (!strcmp(id, "simple-iter-f64")) return integrate_64(N, false, false);
    if (!strcmp(id, "simple-iter-1col-f32")) return integrate_32(N, true, false);
    if (!strcmp(id, "simple-iter-1col-f64")) return integrate_64(N, true, false);
    if (!strcmp(id, "simple-insert-f32")) return insert_32();
    if (!strcmp(id, "simple-insert-f64")) return insert_64();
    if (!strcmp(id, "heavy-compute-f32")) return heavy_32();
    if (!strcmp(id, "heavy-compute-f64")) return heavy_64();
    if (!strcmp(id, "fragmented-iter-f32")) return fragments_32(false);
    if (!strcmp(id, "fragmented-iter-f64")) return fragments_64(true);
    if (!strcmp(id, "add-remove-i32")) return presence_32();
    if (!strcmp(id, "add-remove-i64")) return presence_64();
    if (!strcmp(id, "layout-aos")) return particles();
    if (!strcmp(id, "layout-soa")) return integrate_32(4 * N, false, true);
    if (!strcmp(id, "sparse-mask")) return sparse(false);
    if (!strcmp(id, "sparse-index")) return sparse(true);
    if (!strcmp(id, "churn")) return churn();
    const char *names[] = {"sweeps", "stripe", "fused"};
    for (int mode = SWEEPS; mode <= FUSED; ++mode) {
        for (unsigned n = 1; n <= 8; n *= 2) {
            char name[32];
            snprintf(name, sizeof(name), "rf-%s-%u", names[mode], n);
            if (!strcmp(id, name)) return fusion((enum Schedule)mode, n);
        }
    }
    fputs("unknown ECS workload\n", stderr);
    exit(2);
}

int main(int argc, char **argv) {
    if (argc != 2) return 2;
    Sample s = run(argv[1]);
    if (s.sum == 0 || !s.work || !s.elapsed) return 1;
    printf("{\"id\":\"%s\",\"checksum\":%" PRId64 ",\"work_count\":%" PRIu64
           ",\"kernel_ns\":%" PRIu64 "}\n", argv[1], s.sum, s.work, s.elapsed);
    return 0;
}
