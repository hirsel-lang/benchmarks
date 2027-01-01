// The scalar build maps the three packet names to the scalar kernels at compile time.
// Both builds use the inputs, repeats, checks and JSON line from scalar/main.hirsel.
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

void packet_gemm(const double *, const double *, double *, size_t, size_t, size_t);
void packet_fft(const double *, const double *, const double *, const double *, double *, size_t);
float packet_score(const float *, const float *, size_t, int);

enum { N = 32, H = 512, S = 385, TRIALS = 31, GEMM = 128, FFT = 512, SCORE = 16384 };
static double a[N * N], b[N * N], c[N * N], wr[H], wi[H], out[4 * H];
static float x[S], y[S];

static uint64_t now(void) {
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC, &t)) abort();
    return (uint64_t)t.tv_sec * 1000000000 + t.tv_nsec;
}
static int order(const void *p, const void *q) {
    uint64_t l = *(const uint64_t *)p, r = *(const uint64_t *)q;
    return (l > r) - (l < r);
}
static double median(uint64_t *xs, double reps) {
    qsort(xs, TRIALS, sizeof *xs, order);
    return xs[TRIALS / 2] / reps;
}

int main(void) {
    static uint64_t t[4][TRIALS];
    for (int i = 0; i < N * N; ++i) a[i] = 0.5, b[i] = 0.25;
    for (int i = 0; i < H; ++i) wr[i] = 0.5, wi[i] = -0.25;
    for (int i = 0; i < S; ++i) x[i] = 0.5f, y[i] = 0.25f;
    for (int trial = 0; trial <= TRIALS; ++trial) {
        memset(c, 0, sizeof c);
        memset(out, 0, sizeof out);
        float dot = 0, l2 = 0;
        uint64_t t0 = now();
        for (int r = 0; r < GEMM; ++r) { a[r] = 0.5; packet_gemm(a, b, c, N, N, N); }
        uint64_t t1 = now();
        for (int r = 0; r < FFT; ++r) { a[r] = 0.5; packet_fft(a, b, wr, wi, out, H); }
        uint64_t t2 = now();
        for (int r = 0; r < SCORE; ++r) { x[r % S] = 0.5f; dot = packet_score(x, y, S, 0); }
        uint64_t t3 = now();
        for (int r = 0; r < SCORE; ++r) { x[r % S] = 0.5f; l2 = packet_score(x, y, S, 1); }
        uint64_t t4 = now();
        static const double want[4] = {0.8125, 0.1875, 0.25, 0.25};
        for (int i = 0; i < N * N; ++i) if (c[i] != 4.0) return 1;
        for (int i = 0; i < 4 * H; ++i) if (out[i] != want[i / H]) return 2;
        if (dot != 48.125f || l2 != -24.0625f) return 3;
        if (trial == 0) continue;
        t[0][trial - 1] = t1 - t0, t[1][trial - 1] = t2 - t1;
        t[2][trial - 1] = t3 - t2, t[3][trial - 1] = t4 - t3;
    }
    printf("{\"ok\":1,\"gemm_ns\":%.3f,\"fft_ns\":%.3f,\"dot_ns\":%.3f,\"l2_ns\":%.3f}\n",
           median(t[0], GEMM), median(t[1], FFT), median(t[2], SCORE), median(t[3], SCORE));
    return 0;
}
