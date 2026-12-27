# C binding

Write two files: `radix.h` and `radix.c` (C17). You may add more `.c`/`.h`
files; every `.c` file in the solution directory is compiled and linked.

`radix.h` must declare exactly this interface:

```c
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

typedef struct radix radix;

radix *radix_new(void);                 /* new empty tree */
void   radix_free(radix *t);            /* release all memory */

bool   radix_insert(radix *t, const uint8_t *key, size_t len, int64_t value);
bool   radix_get(const radix *t, const uint8_t *key, size_t len, int64_t *value);
bool   radix_remove(radix *t, const uint8_t *key, size_t len);
bool   radix_longest_prefix(const radix *t, const uint8_t *key, size_t len,
                            size_t *match_len, int64_t *value);
size_t radix_prefix_count(const radix *t, const uint8_t *prefix, size_t len);
size_t radix_prefix_values(const radix *t, const uint8_t *prefix, size_t len,
                           int64_t *out_values, size_t limit);
size_t radix_len(const radix *t);
size_t radix_node_count(const radix *t);
size_t radix_height(const radix *t);
```

- A key or prefix is `len` bytes at `key` (or `prefix`), a pointer into a
  buffer that belongs to the driver (all of a workload's keys sit in one
  contiguous buffer). It is valid only during the call and at most 255 bytes
  long. The pointer may be `NULL` when `len` is 0. Copy what you keep.
- `radix_get` returns `true` and stores the value in `*value` when the key is
  present; otherwise it returns `false` and leaves `*value` untouched.
- `radix_longest_prefix` returns `true` and stores the length in bytes of the
  longest stored prefix of the key in `*match_len` and its value in
  `*value`; otherwise it returns `false` and leaves both untouched.
- `radix_prefix_values` writes the i-th value, in key order, to
  `out_values[i]` and returns the number written (at most `limit`). The
  buffer holds at least `limit` values.
- Allocation failure may be treated as fatal (`abort()`).

Build and run commands used by the benchmark:

```
cc -std=c17 -O3 -mcpu=native -flto -o driver *.c
./driver <case> <n> <reps> <warmup>
```
