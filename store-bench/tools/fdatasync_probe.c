// store-bench host row: write-then-sync latency of the benchmark filesystem.
//
// The stand-in for `fio --ioengine=sync --rw=write --bs=4k --fdatasync=1` (fio is not installed
// on turbo, and the probe needs no root). Three modes, each N iterations of one 4 KiB write:
//   append     pwrite at the end of a growing file, then fdatasync (fio's default shape)
//   overwrite  pwrite into a preallocated, already-synced file, then fdatasync
//   dsync      pwrite on an O_DSYNC handle into a preallocated file (no separate sync call)
// Prints one JSON object per mode: iterations, total ns, IOPS, and latency percentiles taken
// from the sorted per-iteration times (exact, no histogram buckets).
//
// usage: fdatasync-probe DIR [iterations]
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

static uint64_t now_ns(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000000000ull + (uint64_t)ts.tv_nsec;
}

static int cmp_u64(const void *a, const void *b) {
    uint64_t x = *(const uint64_t *)a, y = *(const uint64_t *)b;
    return x < y ? -1 : x > y;
}

static void die(const char *what) {
    fprintf(stderr, "fdatasync-probe: %s: %s\n", what, strerror(errno));
    exit(1);
}

static uint64_t pct(const uint64_t *sorted, size_t n, double p) {
    size_t i = (size_t)(p * (double)n);
    if (i >= n) i = n - 1;
    return sorted[i];
}

static void run(const char *dir, const char *mode, size_t n) {
    char path[4096];
    snprintf(path, sizeof path, "%s/fdatasync-probe-%s.tmp", dir, mode);
    int dsync = strcmp(mode, "dsync") == 0;
    int append = strcmp(mode, "append") == 0;
    int fd = open(path, O_RDWR | O_CREAT | O_TRUNC | (dsync ? O_DSYNC : 0), 0644);
    if (fd < 0) die("open");
    static char buf[4096] __attribute__((aligned(4096)));
    memset(buf, 0x5a, sizeof buf);
    if (!append) {
        // Preallocate and write every block once, so the timed loop changes no file size.
        for (size_t i = 0; i < n; i++)
            if (pwrite(fd, buf, sizeof buf, (off_t)(i * sizeof buf)) != sizeof buf) die("prefill");
        if (fsync(fd) != 0) die("fsync prefill");
    }
    uint64_t *lat = malloc(n * sizeof *lat);
    if (!lat) die("malloc");
    uint64_t t0 = now_ns();
    for (size_t i = 0; i < n; i++) {
        buf[0] = (char)i;
        uint64_t s = now_ns();
        if (pwrite(fd, buf, sizeof buf, (off_t)(i * sizeof buf)) != sizeof buf) die("pwrite");
        if (!dsync && fdatasync(fd) != 0) die("fdatasync");
        lat[i] = now_ns() - s;
    }
    uint64_t total = now_ns() - t0;
    close(fd);
    unlink(path);
    qsort(lat, n, sizeof *lat, cmp_u64);
    printf("{\"mode\":\"%s\",\"block\":4096,\"iterations\":%zu,\"total_ns\":%llu,\"iops\":%.1f,"
           "\"p50_ns\":%llu,\"p95_ns\":%llu,\"p99_ns\":%llu,\"p999_ns\":%llu,\"max_ns\":%llu}\n",
           mode, n, (unsigned long long)total, (double)n * 1e9 / (double)total,
           (unsigned long long)pct(lat, n, 0.50), (unsigned long long)pct(lat, n, 0.95),
           (unsigned long long)pct(lat, n, 0.99), (unsigned long long)pct(lat, n, 0.999),
           (unsigned long long)lat[n - 1]);
    free(lat);
}

int main(int argc, char **argv) {
    if (argc < 2) {
        fprintf(stderr, "usage: %s DIR [iterations]\n", argv[0]);
        return 2;
    }
    size_t n = argc > 2 ? (size_t)strtoull(argv[2], NULL, 10) : 10000;
    if (n == 0) n = 1;
    run(argv[1], "append", n);
    run(argv[1], "overwrite", n);
    run(argv[1], "dsync", n);
    return 0;
}
