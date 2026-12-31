#define _POSIX_C_SOURCE 200809L
#include <inttypes.h>
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

typedef struct {
    int64_t checksum;
    uint64_t work, elapsed;
} Sample;

static uint64_t now(void) {
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC, &t)) abort();
    return (uint64_t)t.tv_sec * 1000000000 + t.tv_nsec;
}

static uint32_t next_word(uint32_t *s) {
    *s ^= *s << 13;
    *s ^= *s >> 17;
    *s ^= *s << 5;
    return *s;
}

static Sample crc32(void) {
    const size_t n = 1u << 20;
    uint8_t *bytes = malloc(n);
    if (!bytes) abort();
    uint32_t seed = 0x2545f491;
    for (size_t i = 0; i < n; ++i) bytes[i] = (uint8_t)next_word(&seed);
    uint32_t table[256];
    for (unsigned i = 0; i < 256; ++i) {
        uint32_t x = i;
        for (int bit = 0; bit < 8; ++bit) {
            x = (x >> 1) ^ (x & 1 ? 0xedb88320 : 0);
        }
        table[i] = x;
    }

    uint64_t work = 0;
    uint32_t crc = 0;
    const uint64_t start = now();
    for (int pass = 0; pass < 16; ++pass) {
        uint32_t state = ~crc;
        for (size_t i = 0; i < n; ++i) {
            state = table[(state ^ bytes[i]) & 255] ^ (state >> 8);
        }
        crc = ~state;
        work += n;
    }
    const uint64_t elapsed = now() - start;
    free(bytes);
    return (Sample){crc, work, elapsed};
}

static void swap(int32_t *a, int32_t *b) {
    int32_t temp = *a;
    *a = *b;
    *b = temp;
}

static void quick(int32_t *a, int low, int high) {
    while (high - low >= 16) {
        int mid = low + (high - low) / 2;
        if (a[mid] < a[low]) swap(a + low, a + mid);
        if (a[high] < a[low]) swap(a + low, a + high);
        if (a[high] < a[mid]) swap(a + mid, a + high);
        int32_t pivot = a[mid];
        int i = low, j = high;
        while (i <= j) {
            while (a[i] < pivot) ++i;
            while (a[j] > pivot) --j;
            if (i <= j) {
                swap(a + i, a + j);
                ++i;
                --j;
            }
        }
        if (j - low < high - i) {
            quick(a, low, j);
            low = i;
        } else {
            quick(a, i, high);
            high = j;
        }
    }
    for (int i = low + 1; i <= high; ++i) {
        int32_t v = a[i];
        int j = i;
        while (j > low && a[j - 1] > v) {
            a[j] = a[j - 1];
            --j;
        }
        a[j] = v;
    }
}

static Sample sorting(void) {
    enum { N = 100000 };
    int32_t *src = malloc(N * sizeof(*src));
    int32_t *values = calloc(N, sizeof(*values));
    if (!src || !values) abort();
    uint32_t seed = 0x9e3779b9;
    for (int i = 0; i < N; ++i) {
        uint32_t bits = next_word(&seed);
        memcpy(src + i, &bits, sizeof(bits));
    }
    uint64_t hash = 0, work = 0;
    const uint64_t start = now();
    for (int r = 0; r < 10; ++r) {
        for (int i = 0; i < N; ++i) values[i] = src[i] ^ r;
        quick(values, 0, N - 1);
        for (int i = 0; i < N; ++i) {
            hash = hash * 31 + (uint64_t)(int64_t)values[i];
            ++work;
        }
    }
    const uint64_t elapsed = now() - start;
    int64_t answer;
    memcpy(&answer, &hash, sizeof(hash));
    free(src);
    free(values);
    return (Sample){answer, work, elapsed};
}

typedef struct {
    double x, y, z, vx, vy, vz, mass;
} Body;

static void initialize(Body b[5]) {
    const double pi = 3.141592653589793, solar = 4 * pi * pi;
    b[0] = (Body){.mass = solar};
    b[1] = (Body){4.84143144246472090, -1.16032004402742839, -1.03622044471123109e-1,
                  1.66007664274403694e-3, 7.69901118419740425e-3, -6.90460016972063023e-5,
                  9.54791938424326609e-4};
    b[2] = (Body){8.34336671824457987, 4.12479856412430479, -4.03523417114321381e-1,
                  -2.76742510726862411e-3, 4.99852801234917238e-3, 2.30417297573763929e-5,
                  2.85885980666130812e-4};
    b[3] = (Body){1.28943695621391310e1, -1.51111514016986312e1, -2.23307578892655734e-1,
                  2.96460137564761618e-3, 2.37847173959480950e-3, -2.96589568540237556e-5,
                  4.36624404335156298e-5};
    b[4] = (Body){1.53796971148509165e1, -2.59193146099879641e1, 1.79258772950371181e-1,
                  2.68067772490389322e-3, 1.62824170038242295e-3, -9.51592254519715870e-5,
                  5.15138902046611451e-5};

    double px = 0, py = 0, pz = 0;
    for (int i = 1; i < 5; ++i) {
        b[i].vx *= 365.24;
        b[i].vy *= 365.24;
        b[i].vz *= 365.24;
        b[i].mass *= solar;
        px += b[i].mass * b[i].vx;
        py += b[i].mass * b[i].vy;
        pz += b[i].mass * b[i].vz;
    }
    b[0].vx = -px / solar;
    b[0].vy = -py / solar;
    b[0].vz = -pz / solar;
}

static double energy(const Body *b) {
    double total = 0;
    for (int i = 0; i < 5; ++i) {
        const Body *a = b + i;
        total += 0.5 * a->mass * (a->vx * a->vx + a->vy * a->vy + a->vz * a->vz);
        for (int j = i + 1; j < 5; ++j) {
            double x = a->x - b[j].x, y = a->y - b[j].y, z = a->z - b[j].z;
            total -= a->mass * b[j].mass / sqrt(x*x + y*y + z*z);
        }
    }
    return total;
}

static Sample orbit(void) {
    Body b[5];
    initialize(b);
    uint64_t work = 0;
    const uint64_t start = now();
    for (int t = 0; t < 1000000; ++t) {
        for (int i = 0; i < 5; ++i) {
            for (int j = i + 1; j < 5; ++j) {
                double x = b[i].x - b[j].x, y = b[i].y - b[j].y, z = b[i].z - b[j].z;
                double r2 = x*x + y*y + z*z;
                double mag = 0.01 / (r2 * sqrt(r2));
                double left = b[j].mass * mag, right = b[i].mass * mag;
                b[i].vx -= x * left;
                b[i].vy -= y * left;
                b[i].vz -= z * left;
                b[j].vx += x * right;
                b[j].vy += y * right;
                b[j].vz += z * right;
                ++work;
            }
        }
        for (int i = 0; i < 5; ++i) {
            b[i].x += 0.01 * b[i].vx;
            b[i].y += 0.01 * b[i].vy;
            b[i].z += 0.01 * b[i].vz;
        }
    }
    const uint64_t elapsed = now() - start;
    double sum = energy(b);
    int64_t answer;
    _Static_assert(sizeof(sum) == sizeof(answer), "requires binary64");
    memcpy(&answer, &sum, sizeof(sum));
    return (Sample){answer, work, elapsed};
}

int main(int argc, char **argv) {
    if (argc != 2) return 2;
    Sample s;
    if (!strcmp(argv[1], "crc32")) s = crc32();
    else if (!strcmp(argv[1], "sort")) s = sorting();
    else if (!strcmp(argv[1], "nbody")) s = orbit();
    else return 2;
    const char *live = s.checksum != 0 && s.work > 0 ? "true" : "false";
    return printf("{\"id\":\"%s\",\"checksum\":\"%" PRId64 "\",\"work_count\":%" PRIu64
                  ",\"live\":%s,\"kernel_ns\":%" PRIu64 "}\n",
                  argv[1], s.checksum, s.work, live, s.elapsed) < 0;
}
