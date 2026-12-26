#include <assert.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

typedef uint64_t U;
typedef unsigned char Byte;
typedef struct { Byte *data; U n; } Block;
enum { OPS = 1048576, BATCH = 64 };
typedef Block Batch[BATCH];
typedef struct {
    pthread_mutex_t lock;
    pthread_cond_t space, ready;
    Batch *queue[4];
    unsigned head, size;
} Pipe;
typedef struct {
    U id, result;
    Pipe *pipe;
    Block initial;
} Worker;

static U advance(U x) {
    return x * 6364136223846793005ULL + 1442695040888963407ULL;
}

static Block block(U n, U x) {
    Byte *data = malloc(n);
    assert(data);
    memset(data, x >> 32, n);
    data[n - 1] = x >> 48;
    __asm__ volatile("" : : "r"(data) : "memory");
    return (Block){data, n};
}

static U release(Block b) {
    if (!b.data) return 0;
    U sum = b.n * 65536 + b.data[0] * 256 + b.data[b.n - 1];
    free(b.data);
    return sum;
}

static U churn(U id, int larson) {
    U count = larson ? 5000 : 10000;
    Block *slots = calloc(count, sizeof(Block));
    assert(slots);
    U x = 4141 + id, sum = 0;
    for (U i = 0; i < count; ++i) {
        x = advance(x);
        if (larson || !(x >> 63)) slots[i] = block(8 + (x >> 16) % 992, x);
    }
    for (U j = 0; j < OPS; ++j) {
        x = advance(x);
        U r = x >> 24;
        U i = larson ? r % count : x % 5 == 0 ? 2000 + r % 8000 : r % 2000;
        int occupied = slots[i].data != NULL;
        if (occupied) {
            sum += release(slots[i]);
            slots[i] = (Block){0};
        }
        if (larson || !occupied) {
            U base = 8ULL << ((x >> 8) % 9);
            U n = larson ? 8 + (x >> 8) % 992 : base + ((x >> 12) & (base - 1));
            slots[i] = block(n, x);
        }
    }
    for (U i = 0; i < count; ++i) sum += release(slots[i]);
    free(slots);
    return sum;
}

static U scratch(Worker *w) {
    U sum = release(w->initial);
    for (U i = 0; i < 16384; ++i) {
        Block b = block(16, advance(w->id + i));
        U k = 0;
        for (U j = 0; j < 4096; ++j) k = ++b.data[k] & 15;
        sum += release(b) + k;
    }
    return sum;
}

static Batch *batch(U x) {
    Batch *b = malloc(sizeof(Batch));
    assert(b);
    for (U i = 0; i < BATCH; ++i) (*b)[i] = block(64, advance(x + i));
    return b;
}

static U consume(Batch *b) {
    U sum = 0;
    for (U i = 0; i < BATCH; ++i) sum += release((*b)[i]);
    free(b);
    return sum;
}

static U transfer(Worker *w) {
    Pipe *p = w->pipe;
    U sum = 0;
    if (!p) {
        for (U i = 0; i < OPS; i += BATCH) sum += consume(batch(i));
    } else if (w->id % 2 == 0) {
        for (U i = 0; i < 2 * OPS; i += BATCH) {
            Batch *b = batch(w->id * OPS + i);
            pthread_mutex_lock(&p->lock);
            while (p->size == 4) pthread_cond_wait(&p->space, &p->lock);
            p->queue[(p->head + p->size++) % 4] = b;
            pthread_cond_signal(&p->ready);
            pthread_mutex_unlock(&p->lock);
        }
    } else {
        for (U i = 0; i < 2 * OPS; i += BATCH) {
            pthread_mutex_lock(&p->lock);
            while (!p->size) pthread_cond_wait(&p->ready, &p->lock);
            Batch *b = p->queue[p->head++ % 4];
            --p->size;
            pthread_cond_signal(&p->space);
            pthread_mutex_unlock(&p->lock);
            sum += consume(b);
        }
    }
    return sum;
}

static const char *name;
static void *run(void *arg) {
    Worker *w = arg;
    if (!strcmp(name, "xmalloc")) w->result = transfer(w);
    else if (!strcmp(name, "cache-scratch")) w->result = scratch(w);
    else w->result = churn(w->id, !strcmp(name, "larson"));
    return NULL;
}

static U now(void) {
    struct timespec t;
    int status = clock_gettime(CLOCK_MONOTONIC, &t);
    assert(status == 0);
    return t.tv_sec * 1000000000ULL + t.tv_nsec;
}

int main(int argc, char **argv) {
    assert(argc == 3 || argc == 4);
    name = argv[1];
    unsigned n = atoi(argv[2]);
    assert(n == 1 || n == 4 || n == 8 || n == 16);
    U start = argc == 3 ? now() : 0, sum = 0;
    pthread_t threads[16];
    Worker workers[16] = {0};
    Pipe pipes[8] = {0};
    for (unsigned i = 0; i < n; ++i) {
        Worker *w = &workers[i];
        w->id = i;
        if (!strcmp(name, "cache-scratch")) w->initial = block(16, i);
        if (!strcmp(name, "xmalloc") && n > 1) {
            Pipe *p = w->pipe = &pipes[i / 2];
            if (i % 2 == 0) {
                pthread_mutex_init(&p->lock, NULL);
                pthread_cond_init(&p->space, NULL);
                pthread_cond_init(&p->ready, NULL);
            }
        }
        if (pthread_create(&threads[i], NULL, run, w)) abort();
    }
    for (unsigned i = 0; i < n; ++i) {
        if (pthread_join(threads[i], NULL)) abort();
        sum += workers[i].result;
    }
    if (argc == 3) printf("%lu %lu\n", sum, now() - start);
    else printf("%lu\n", sum);
}
