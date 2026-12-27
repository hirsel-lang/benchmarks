// peer corpus FILE BYTES       text and records, compressed into FILE at level 3
// peer decode FILE BYTES COUNT  decompress FILE COUNT times into one buffer
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

typedef struct ZSTD_DCtx_s ZSTD_DCtx;
size_t ZSTD_compressBound(size_t size);
size_t ZSTD_compress(void *out, size_t cap, const void *in, size_t size, int level);
ZSTD_DCtx *ZSTD_createDCtx(void);
size_t ZSTD_decompressDCtx(ZSTD_DCtx *ctx, void *out, size_t cap, const void *in, size_t size);
unsigned ZSTD_isError(size_t code);
const char *ZSTD_versionString(void);

static uint64_t state = 7;

static uint32_t next(void) {
    state = state * 6364136223846793005u + 1442695040888963407u;
    return (uint32_t)(state >> 33);
}

static uint64_t digest(const unsigned char *data, size_t size) {
    uint64_t h = 0xcbf29ce484222325u;
    for (size_t i = 0; i < size; i++) h = (h ^ data[i]) * 0x100000001b3u;
    return h;
}

static void fill(char *out, size_t size) {
    static const char *words[] = {"the", "of", "request", "store", "table", "index", "value", "commit", "reader", "and",
                                  "snapshot", "when", "page", "journal", "to", "in", "frame", "buffer", "a", "is"};
    size_t at = 0;
    while (at < size) {
        char line[256];
        int n;
        if (next() % 3 == 0) {
            n = snprintf(line, sizeof line, "{\"id\":%u,\"kind\":\"%s\",\"at\":%u,\"ok\":%s}\n", next() % 1000000,
                         words[next() % 20], 1700000000 + next() % 10000000, next() % 4 ? "true" : "false");
        } else {
            n = 0;
            for (uint32_t k = 5 + next() % 10; k; k--) {
                uint32_t a = next() % 20, b = next() % 20;
                n += snprintf(line + n, sizeof line - n, "%s%s", words[a < b ? a : b], k == 1 ? ".\n" : " ");
            }
        }
        if ((size_t)n > size - at) n = (int)(size - at);
        memcpy(out + at, line, n);
        at += n;
    }
}

int main(int argc, char **argv) {
    if (argc < 4) return 2;
    size_t size = strtoull(argv[3], 0, 10), cap = ZSTD_compressBound(size);
    unsigned char *plain = malloc(size), *wire = malloc(cap);
    if (!strcmp(argv[1], "corpus")) {
        fill((char *)plain, size);
        size_t n = ZSTD_compress(wire, cap, plain, size, 3);
        FILE *f = fopen(argv[2], "wb");
        if (ZSTD_isError(n) || !f || fwrite(wire, 1, n, f) != n || fclose(f)) return 1;
        printf("%016llx\n", (unsigned long long)digest(plain, size));
        return 0;
    }
    FILE *f = fopen(argv[2], "rb");
    if (!f) return 1;
    size_t n = fread(wire, 1, cap, f);
    unsigned long count = strtoul(argv[4], 0, 10);
    ZSTD_DCtx *ctx = ZSTD_createDCtx();
    struct timespec a, b;
    clock_gettime(CLOCK_MONOTONIC, &a);
    for (unsigned long i = 0; i < count; i++)
        if (ZSTD_decompressDCtx(ctx, plain, size, wire, n) != size) return 1;
    clock_gettime(CLOCK_MONOTONIC, &b);
    printf("{\"decode_ns\":%lld,\"bytes\":%llu,\"digest\":\"%016llx\",\"library\":\"%s\"}\n",
           (b.tv_sec - a.tv_sec) * 1000000000ll + b.tv_nsec - a.tv_nsec, (unsigned long long)size * count,
           (unsigned long long)digest(plain, size), ZSTD_versionString());
}
