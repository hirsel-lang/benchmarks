# C binding

Write two files: `heap.h` and `heap.c` (C17). You may add more `.c`/`.h`
files; every `.c` file in the solution directory is compiled and linked.

`heap.h` must declare exactly this interface:

```c
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

typedef struct heap heap;

heap  *heap_new(void);                  /* new empty heap */
heap  *heap_build(const int64_t *keys, const int64_t *values, size_t count);
void   heap_free(heap *h);              /* release all memory */

void   heap_push(heap *h, int64_t key, int64_t value);
bool   heap_peek(const heap *h, int64_t *key, int64_t *value);
bool   heap_pop(heap *h, int64_t *key, int64_t *value);
bool   heap_replace(heap *h, int64_t key, int64_t value,
                    int64_t *old_key, int64_t *old_value);
void   heap_push_pop(heap *h, int64_t key, int64_t value,
                     int64_t *out_key, int64_t *out_value);
size_t heap_len(const heap *h);
void   heap_slot(const heap *h, size_t i, int64_t *key, int64_t *value);
```

- `heap_build` is the specification's `build`: it returns a new heap of the
  `count` entries `(keys[i], values[i])`. `count` may be 0. The input arrays
  belong to the caller and must not be modified or kept.
- `heap_peek` and `heap_pop` return `true` and store the entry in `*key` and
  `*value` when the heap is not empty; otherwise they return `false` and leave
  `*key` and `*value` untouched.
- `heap_replace` stores the removed entry in `*old_key` and `*old_value` and
  returns `true`; if the heap was empty it adds the entry, returns `false`,
  and leaves `*old_key` and `*old_value` untouched.
- `heap_push_pop` always stores an entry in `*out_key` and `*out_value`.
- `heap_slot` stores the entry at position `i` of the tree (`i < heap_len(h)`).
- Allocation failure may be treated as fatal (`abort()`).

Build and run commands used by the benchmark:

```
cc -std=c17 -O3 -mcpu=native -flto -o driver *.c
./driver <case> <n> <reps> <warmup>
```
