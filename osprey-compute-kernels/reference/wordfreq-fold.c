/* Fold control for wordfreq. The weighted oracle lets each token contribute
 * its bucket weight directly, preserving the exact checksum without a table. */
#include <stdio.h>
#include <stdint.h>
#include "bench_seed.h"
int main(void) {
    int64_t result = 0;
    for (int64_t i = 0; i < 200000; ++i)
        result += hash_at(BENCH_SEED, i) % 8 + 1;
    printf("%lld\n", (long long)result);
    return 0;
}
