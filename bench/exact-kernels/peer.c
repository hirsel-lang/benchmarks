// The C side of hirsel/main.hirsel, with the same operations in the same order: KERNEL SIZE REPS.
// Build without contraction, so every arm rounds alike. The vector kernels need AVX2.
#include <immintrin.h>
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

enum { TRIALS = 15 };
typedef uint64_t u64;
#ifdef __AVX2__
typedef double f64x4 __attribute__((vector_size(32)));
#endif

static double begin[35] = {
    0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0,
    4.841431442464721, -1.1603200440274284, -0.10362204447112311,
    0.001660076642744037, 0.007699011184197404, -0.0000690460016972063, 0.0009547919384243266,
    8.34336671824458, 4.124798564124305, -0.4035234171143214,
    -0.002767425107268624, 0.004998528012349172, 0.000023041729757376393, 0.0002858859806661308,
    12.894369562139131, -15.111151401698631, -0.22330757889265573,
    0.002964601375647616, 0.0023784717395948095, -0.000029658956854023756, 0.00004366244043351563,
    15.379697114850917, -25.919314609987964, 0.17925877295037118,
    0.0026806777249038932, 0.001628241700382423, -0.00009515922545197159, 0.000051513890204661145,
};
static double *cols, *tri;
static u64 masks[512], *rows, lanes[4];

static u64 now(void) {
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC, &t)) abort();
    return (u64)t.tv_sec * 1000000000 + t.tv_nsec;
}
static int order(const void *p, const void *q) {
    u64 l = *(const u64 *)p, r = *(const u64 *)q;
    return (l > r) - (l < r);
}
static u64 mix(u64 h, u64 x) { return (h ^ x) * 1099511628211u; }
static u64 bits(double x) {
    u64 b;
    memcpy(&b, &x, 8);
    return b;
}

static inline double splat1(double x) { return x; }
static inline double sqrt1(double x) { return sqrt(x); }
static inline double lane1(double x, int i) { (void)i; return x; }
#ifdef __AVX2__
static inline f64x4 splat4(double x) { return (f64x4)_mm256_set1_pd(x); }
static inline f64x4 sqrt4(f64x4 x) { return (f64x4)_mm256_sqrt_pd((__m256d)x); }
static inline double lane4(f64x4 x, int i) { return x[i]; }
static inline f64x4 starts(double x) {
    return (f64x4){x, x + 0.00390625, x + 0.0078125, x + 0.01171875};
}
#endif

#define BODY(T, W, i) \
    T x##i = (i == 1) ? second : splat##W(p[7 * i]); \
    T y##i = splat##W(p[7 * i + 1]), z##i = splat##W(p[7 * i + 2]); \
    T vx##i = splat##W(p[7 * i + 3]), vy##i = splat##W(p[7 * i + 4]), vz##i = splat##W(p[7 * i + 5]); \
    const T m##i = splat##W(p[7 * i + 6]);
#define PAIR(T, W, i, j) { \
    T x = x##i - x##j, y = y##i - y##j, z = z##i - z##j; \
    T d = x * x + y * y + z * z; \
    T g = dt / (d * sqrt##W(d)); \
    T a = m##j * g, b = m##i * g; \
    vx##i = vx##i - x * a; vy##i = vy##i - y * a; vz##i = vz##i - z * a; \
    vx##j = vx##j + x * b; vy##j = vy##j + y * b; vz##j = vz##j + z * b; }
#define MOVE(i) x##i = x##i + dt * vx##i; y##i = y##i + dt * vy##i; z##i = z##i + dt * vz##i;
#define FOLD(W, i) \
    h = mix(h, bits(lane##W(x##i, j))); h = mix(h, bits(lane##W(y##i, j))); h = mix(h, bits(lane##W(z##i, j))); \
    h = mix(h, bits(lane##W(vx##i, j))); h = mix(h, bits(lane##W(vy##i, j))); h = mix(h, bits(lane##W(vz##i, j)));
#define NBODY(NAME, T, W, START, COUNT) \
    __attribute__((noinline)) static u64 NAME(const double *p, u64 steps) { \
        const T dt = splat##W(0.01), second = START(p[7]); \
        BODY(T, W, 0) BODY(T, W, 1) BODY(T, W, 2) BODY(T, W, 3) BODY(T, W, 4) \
        for (u64 s = 0; s < steps; s++) { \
            PAIR(T, W, 0, 1) PAIR(T, W, 0, 2) PAIR(T, W, 0, 3) PAIR(T, W, 0, 4) PAIR(T, W, 1, 2) \
            PAIR(T, W, 1, 3) PAIR(T, W, 1, 4) PAIR(T, W, 2, 3) PAIR(T, W, 2, 4) PAIR(T, W, 3, 4) \
            MOVE(0) MOVE(1) MOVE(2) MOVE(3) MOVE(4) \
        } \
        u64 answer = 14695981039346656037u; \
        for (int j = 4 - COUNT; j < 4; j++) { \
            u64 h = 14695981039346656037u; \
            FOLD(W, 0) FOLD(W, 1) FOLD(W, 2) FOLD(W, 3) FOLD(W, 4) \
            if (COUNT == 1) return h; \
            lanes[j] = h; \
            answer = mix(answer, h); \
        } \
        return answer; \
    }
NBODY(nbody, double, 1, splat1, 1)
#ifdef __AVX2__
NBODY(nbody_packet, f64x4, 4, splat4, 1)
NBODY(nbody_packet_all, f64x4, 4, starts, 4)
#endif

__attribute__((noinline)) static u64 mandelbrot(u64 n) {
    double scale = 2.0 / (double)n;
    u64 inside = 0;
    for (u64 y = 0; y < n; y++) {
        double ci = scale * (double)y - 1.0;
        for (u64 x = 0; x < n; x++) {
            double cr = scale * (double)x - 1.5, r = 0.0, i = 0.0;
            u64 left = 50;
            while (left > 0 && r * r + i * i <= 4.0) {
                double ri = r * i;
                r = r * r - i * i + cr;
                i = ri + ri + ci;
                left--;
            }
            if (left == 0 && r * r + i * i <= 4.0) inside++;
        }
    }
    return inside;
}

#ifdef __AVX2__
__attribute__((noinline)) static u64 mandelbrot_packet(u64 n) {
    double scale = 2.0 / (double)n;
    const __m256d limit = _mm256_set1_pd(4.0);
    u64 inside = 0;
    for (u64 y = 0; y < n; y++) {
        f64x4 ci = splat4(scale * (double)y - 1.0);
        for (u64 x = 0; x < n; x += 8) {
            f64x4 c0 = (f64x4)_mm256_loadu_pd(cols + x), c1 = (f64x4)_mm256_loadu_pd(cols + x + 4);
            f64x4 r0 = splat4(0.0), r1 = r0, i0 = r0, i1 = r0;
            u64 live = 255;
            for (u64 left = 50; left > 0 && live != 0; left -= 5) {
                for (int k = 0; k < 5; k++) {
                    f64x4 q0 = r0 * i0, q1 = r1 * i1;
                    r0 = r0 * r0 - i0 * i0 + c0;
                    r1 = r1 * r1 - i1 * i1 + c1;
                    i0 = q0 + q0 + ci;
                    i1 = q1 + q1 + ci;
                }
                f64x4 m0 = r0 * r0 + i0 * i0, m1 = r1 * r1 + i1 * i1;
                live = (u64)_mm256_movemask_pd(_mm256_cmp_pd((__m256d)m0, limit, _CMP_LE_OQ)) |
                       (u64)_mm256_movemask_pd(_mm256_cmp_pd((__m256d)m1, limit, _CMP_LE_OQ)) << 4;
            }
            inside += __builtin_popcountll(live);
        }
    }
    return inside;
}
#endif

__attribute__((noinline)) static void times(const double *v, double *out, u64 n, int transpose) {
    for (u64 i = 0; i < n; i++) {
        double sum = 0.0;
        for (u64 j = 0; j < n; j++) {
            u64 k = i + j;
            sum += v[j] / (double)(k * (k + 1) / 2 + (transpose ? j : i) + 1);
        }
        out[i] = sum;
    }
}

#ifdef __AVX2__
__attribute__((noinline)) static void times_packet(const double *v, double *out, u64 n, int transpose) {
    for (u64 i = 0; i < n; i++) {
        double fi = (double)i;
        const double *base = tri + (transpose ? i + 1 : i);
        f64x4 add = splat4(transpose ? -fi : fi + 1.0), lo = splat4(0.0), hi = lo;
        for (u64 j = 0; j < n; j += 8) {
            f64x4 a = (f64x4)_mm256_loadu_pd(base + j), b = (f64x4)_mm256_loadu_pd(base + j + 4);
            f64x4 x = (f64x4)_mm256_loadu_pd(v + j), y = (f64x4)_mm256_loadu_pd(v + j + 4);
            lo = lo + x / (a + add);
            hi = hi + y / (b + add);
        }
        f64x4 s = lo + hi;
        out[i] = s[0] + s[1] + s[2] + s[3];
    }
}
#endif

typedef void Times(const double *, double *, u64, int);

static u64 spectral(u64 n, Times *mul) {
    double *u = malloc(n * 8), *v = calloc(n, 8), *t = calloc(n, 8);
    if (!u || !v || !t) abort();
    for (u64 i = 0; i < n; i++) u[i] = 1.0;
    for (int k = 0; k < 10; k++) {
        mul(u, t, n, 0);
        mul(t, v, n, 1);
        mul(v, t, n, 0);
        mul(t, u, n, 1);
    }
    double uv = 0.0, vv = 0.0;
    for (u64 i = 0; i < n; i++) {
        uv += u[i] * v[i];
        vv += v[i] * v[i];
    }
    free(u);
    free(v);
    free(t);
    return bits(sqrt(uv / vv));
}

__attribute__((noinline)) static u64 fannkuch(u64 n) {
    uint32_t *perm1 = malloc(n * 4), *perm = calloc(n, 4), *count = calloc(n, 4);
    if (!perm1 || !perm || !count) abort();
    for (u64 i = 0; i < n; i++) perm1[i] = i;
    u64 most = 0, check = 0, turn = 0, r = n;
    for (;; turn++) {
        for (; r != 1; r--) count[r - 1] = r;
        for (u64 i = 0; i < n; i++) perm[i] = perm1[i];
        u64 flips = 0;
        for (u64 k; (k = perm[0]) != 0; flips++)
            for (u64 i = 0, j = k; i < j; i++, j--) {
                uint32_t x = perm[i];
                perm[i] = perm[j];
                perm[j] = x;
            }
        if (flips > most) most = flips;
        check = turn % 2 == 0 ? check + flips : check - flips;
        for (;; r++) {
            if (r == n) {
                free(perm1);
                free(perm);
                free(count);
                return check * 1000 + most;
            }
            uint32_t first = perm1[0];
            for (u64 i = 0; i < r; i++) perm1[i] = perm1[i + 1];
            perm1[r] = first;
            if (--count[r] > 0) break;
        }
    }
}

__attribute__((noinline)) static u64 lcs_rows(u64 lines, u64 words) {
    for (u64 row = lines; row-- > 0;) {
        u64 id = row * 7 % 64, carry = 0;
        for (u64 w = 0; w < words; w++) {
            u64 open = ~rows[(row + 1) * words + w], hit = open & masks[id * words + w];
            u64 sum = open + hit, next = sum + carry;
            carry = sum < open || next < sum;
            rows[row * words + w] = ~(next | (open & ~hit));
        }
    }
    u64 h = 14695981039346656037u;
    for (u64 w = 0; w < words; w++) h = mix(h, rows[w]);
    return h;
}

static u64 once(const char *kernel, u64 n) {
    if (!strcmp(kernel, "nbody")) return nbody(begin, n);
    if (!strcmp(kernel, "mandelbrot")) return mandelbrot(n);
    if (!strcmp(kernel, "spectral-norm")) return spectral(n, times);
    if (!strcmp(kernel, "fannkuch")) return fannkuch(n);
    if (!strcmp(kernel, "row4")) return lcs_rows(n, 4);
    if (!strcmp(kernel, "row8")) return lcs_rows(n, 8);
#ifdef __AVX2__
    if (!strcmp(kernel, "nbody-simd")) return nbody_packet(begin, n);
    if (!strcmp(kernel, "nbody-simd-all")) return nbody_packet_all(begin, n);
    if (!strcmp(kernel, "mandelbrot-simd")) return mandelbrot_packet(n);
    if (!strcmp(kernel, "spectral-norm-simd")) return spectral(n, times_packet);
#endif
    exit(3);
}

int main(int argc, char **argv) {
    if (argc != 4) return 2;
    volatile u64 size = strtoull(argv[2], 0, 10);
    u64 n = size, reps = strtoull(argv[3], 0, 10), took[TRIALS], answer = 0;
    for (int i = 0; i < 5; i++) {
        for (int k = 3; k < 6; k++) begin[i * 7 + k] *= 365.24;
        begin[i * 7 + 6] *= 39.47841760435743;
    }
    cols = malloc(n * 8);
    tri = malloc((2 * n + 8) * 8);
    rows = calloc((n + 1) * 8, 8);
    if (!cols || !tri || !rows) return 4;
    double scale = 2.0 / (double)n;
    for (u64 x = 0; x < n; x++) cols[x] = scale * (double)x - 1.5;
    for (u64 k = 0; k < 2 * n + 8; k++) tri[k] = (double)k * ((double)k + 1.0) * 0.5;
    u64 x = 88172645463325252u;
    for (int i = 0; i < 512; i++) {
        x ^= x << 13;
        x ^= x >> 7;
        x ^= x << 17;
        masks[i] = x;
    }
    for (int t = 0; t < TRIALS; t++) {
        u64 from = now();
        for (u64 r = 0; r < reps; r++) {
            u64 got = once(argv[1], size);
            if ((t || r) && got != answer) return 3;
            answer = got;
        }
        took[t] = now() - from;
    }
    qsort(took, TRIALS, sizeof *took, order);
    printf("{\"answer\":\"%llu\",", (unsigned long long)answer);
    if (!strcmp(argv[1], "nbody-simd-all")) {
        for (int i = 0; i < 4; i++) printf("\"lane%d\":\"%llu\",", i, (unsigned long long)lanes[i]);
    }
    printf("\"kernel_ns\":%llu}\n", (unsigned long long)(took[TRIALS / 2] / reps));
}
