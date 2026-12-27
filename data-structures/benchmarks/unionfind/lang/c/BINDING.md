# C binding

Write two files: `unionfind.h` and `unionfind.c` (C17). You may add more
`.c`/`.h` files; every `.c` file in the solution directory is compiled and
linked.

`unionfind.h` must declare exactly this interface:

```c
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

typedef struct unionfind unionfind;

unionfind *uf_new(uint32_t n);                       /* new(n); n may be 0 */
void       uf_free(unionfind *uf);                   /* release all memory */

uint32_t uf_find(unionfind *uf, uint32_t x);
bool     uf_union(unionfind *uf, uint32_t a, uint32_t b);
bool     uf_connected(unionfind *uf, uint32_t a, uint32_t b);
uint32_t uf_set_size(unionfind *uf, uint32_t x);
uint32_t uf_sets(const unionfind *uf);
uint32_t uf_len(const unionfind *uf);
uint32_t uf_parent(const unionfind *uf, uint32_t x);
```

- Elements and counts are `uint32_t`; `n` is less than 2^31.
- `uf_union` is the specification's `union`.
- `uf_new(0)` returns a valid structure (not `NULL`).
- `uf_find`, `uf_union`, `uf_connected` and `uf_set_size` may shorten paths,
  so they take a non-`const` pointer; `uf_parent` must not change anything.
- Allocation failure may be treated as fatal (`abort()`).

Build and run commands used by the benchmark:

```
cc -std=c17 -O3 -mcpu=native -flto -o driver *.c
./driver <case> <n> <reps> <warmup>
```
