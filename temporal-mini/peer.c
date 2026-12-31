#define _POSIX_C_SOURCE 200809L
#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <zlib.h>

static const uint64_t basis = UINT64_C(14695981039346656037);
static const uint64_t prime = UINT64_C(1099511628211);

typedef struct {
    unsigned char *data;
    size_t used;
    uint64_t events, rolling, output, wal_bytes, commits;
} Batch;

static void fail(const char *reason) {
    fprintf(stderr, "%s\n", reason);
    exit(2);
}

static unsigned number(const char *text, unsigned limit) {
    char *end;
    unsigned long n = strtoul(text, &end, 10);
    if (*end || n == 0 || n > limit) fail("invalid count or batch");
    return (unsigned)n;
}

static void little(unsigned char *dst, uint64_t x, unsigned width) {
    for (unsigned i = 0; i < width; ++i) {
        dst[i] = (unsigned char)x;
        x >>= 8;
    }
}

static void emit(Batch *b, unsigned id, unsigned seq, unsigned kind, unsigned aux,
                 const char *key, const char *payload) {
    const size_t k = strlen(key), p = strlen(payload);
    const size_t body = 44 + k + p;
    if (b->used + body + 4 > 524288) fail("batch overflow");
    unsigned char *dst = b->data + b->used;
    memcpy(dst, "BWL1\0", 5);
    dst[5] = kind;
    little(dst + 6, k, 2);
    little(dst + 8, id, 8);
    little(dst + 16, seq, 8);
    little(dst + 24, 0, 8);
    little(dst + 32, aux, 8);
    little(dst + 40, p, 4);
    memcpy(dst + 44, key, k);
    memcpy(dst + 44 + k, payload, p);
    const uint32_t crc = crc32(0, dst, (uInt)body);
    little(dst + body, crc, 4);
    b->used += body + 4;
    b->rolling = (b->rolling ^ crc) * prime;
    b->events++;
}

static void workflow(Batch *b, unsigned id) {
    static const char *keys[] = {"step_1", "step_2", "step_3"};
    char result[32] = "";
    emit(b, id, 1, 1, id, "seq3", "");
    for (unsigned step = 0; step < 3; ++step) {
        const unsigned seq = 2 + 2 * step;
        emit(b, id, seq, 2, 1, keys[step], "");
        const size_t value = id + strlen(result);
        snprintf(result, sizeof result, "ok-%u-%zu", step + 1, value);
        emit(b, id, seq + 1, 3, 1, keys[step], result);
    }
    emit(b, id, 8, 9, 0, "seq3", result);
    for (const char *p = result; *p; ++p)
        b->output = (b->output ^ (unsigned char)*p) * prime;
}

static void write_all(int fd, const unsigned char *p, size_t remaining) {
    while (remaining) {
        ssize_t n = write(fd, p, remaining);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) fail("write failed");
        p += n;
        remaining -= n;
    }
}

int main(int argc, char **argv) {
    if (argc != 4) fail("expected mode workflows batch");
    const char *mode = argv[1];
    const unsigned count = number(argv[2], 10000), batch = number(argv[3], 1000);
    const int sync = !strcmp(mode, "fsync");
    int fd = -1;
    if (sync || !strcmp(mode, "buffered")) {
        fd = open("seq3.wal", O_WRONLY | O_CREAT | O_EXCL, 0666);
        if (fd < 0) fail("cannot create WAL");
        write_all(fd, (const unsigned char *)"BFWAL001", 8);
    } else if (strcmp(mode, "in-mem")) {
        fail("invalid mode");
    }
    Batch b = {.data = malloc(524288), .rolling = basis, .output = basis, .wal_bytes = 8};
    if (!b.data) fail("allocation failed");
    for (unsigned id = 1; id <= count; ++id) {
        workflow(&b, id);
        if (id % batch && id != count) continue;
        if (fd >= 0) {
            write_all(fd, b.data, b.used);
            if (sync && fsync(fd)) fail("sync failed");
        }
        b.wal_bytes += b.used;
        b.commits++;
        b.used = 0;
    }
    if (fd >= 0 && close(fd)) fail("close failed");
    free(b.data);
    const uint64_t checksum = (b.output ^ (uint32_t)b.rolling) * prime;
    if (printf("{\"mode\":\"%s\",\"steps\":3,\"workflows\":%u,\"batch\":%u,"
               "\"replay\":0,\"events\":%" PRIu64 ",\"wal_bytes\":%" PRIu64
               ",\"commits\":%" PRIu64 ",\"checksum\":%" PRIu64 "}\n",
               mode, count, batch, b.events, b.wal_bytes, b.commits, checksum) < 0
            || fflush(stdout)) fail("summary write failed");
    return 0;
}
