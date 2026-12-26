#include <math.h>
#ifndef STOCK_MATH
#define cosf(x) ((float)cos((double)(float)(x)))
#define sinf(x) ((float)sin((double)(float)(x)))
#define powf(x,y) ((float)pow((double)(float)(x),(double)(float)(y)))
#define expf(x) ((float)exp((double)(float)(x)))
#endif
#include <stdint.h>
#include <pthread.h>
#define TESTING
#ifdef Q8
#include "upstream/runq.c"
#else
#include "upstream/run.c"
#endif

typedef struct {
    Transformer model;
    int *prompt, count, steps;
    uint64_t start, end;
    int *tokens;
    float *scores;
} Request;

static uint64_t nanos(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return ts.tv_sec * 1000000000ull + ts.tv_nsec;
}

static void *infer(void *arg) {
    Request *r = arg;
    int token = r->prompt[0], n = r->model.config.vocab_size;
    r->start = nanos();
    for (int pos = 0; pos < r->steps; ++pos) {
        float *scores = forward(&r->model, token, pos);
        int best = sample_argmax(scores, n);
        token = pos + 1 < r->count ? r->prompt[pos + 1] : best;
        r->tokens[pos] = token;
        memcpy(r->scores + (size_t)pos*n, scores, n*sizeof(float));
    }
    r->end = nanos();
    return NULL;
}

int main(int argc, char **argv) {
    if (argc != 6) return 1;
    int steps = atoi(argv[4]), width = atoi(argv[5]);
    if (width != 1 && width != 2) return 1;
    Request a = {0};
    build_transformer(&a.model, argv[1]);
    int n = a.model.config.vocab_size;
    Tokenizer t;
    build_tokenizer(&t, argv[2], n);
    a.prompt = calloc(strlen(argv[3])+3, sizeof(int));
    encode(&t, argv[3], 1, 0, a.prompt, &a.count);
    if (steps < a.count || steps > a.model.config.seq_len) return 1;
    a.steps = steps;
    size_t sz = (size_t)steps*n*sizeof(float);
    a.scores = calloc(1, sz);
    a.tokens = calloc(steps, sizeof(int));
    pthread_t thread;
    Request b = a;
    if (width == 2) {
        malloc_run_state(&b.model.state, &b.model.config);
        b.scores = calloc(1, sz);
        b.tokens = calloc(steps, sizeof(int));
        if (pthread_create(&thread, NULL, infer, &b)) return 2;
    }
    infer(&a);
    if (width == 2) {
        if (pthread_join(thread, NULL) || memcmp(a.tokens, b.tokens, steps*4)
            || memcmp(a.scores, b.scores, sz)) return 3;
        if (b.start < a.start) a.start = b.start;
        if (b.end > a.end) a.end = b.end;
        free_run_state(&b.model.state);
        free(b.scores);
        free(b.tokens);
    }
    FILE *f = fopen("target/c.out", "wb");
    if (!f || fwrite(&a.count, 4, 1, f) != 1 ||
        fwrite(a.prompt, 4, a.count, f) != (size_t)a.count ||
        fwrite(a.tokens, 4, steps, f) != (size_t)steps ||
        fwrite(a.scores, 1, sz, f) != sz || fclose(f)) return 4;
    printf("%d %llu\n", steps*width, (unsigned long long)(a.end-a.start));
    free_tokenizer(&t);
    free_transformer(&a.model);
    free(a.prompt);
    free(a.tokens);
    free(a.scores);
}
