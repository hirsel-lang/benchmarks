# C binding

Write two files: `skiplist.h` and `skiplist.c` (C17). You may add more `.c`/`.h`
files; every `.c` file in the solution directory is compiled and linked.

`skiplist.h` must declare exactly this interface:

```c
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

typedef struct skiplist skiplist;

skiplist *skiplist_new(void);              /* new empty list */
void   skiplist_free(skiplist *t);         /* release all memory */

bool   skiplist_insert(skiplist *t, int64_t key, int64_t value);
bool   skiplist_get(const skiplist *t, int64_t key, int64_t *value);
bool   skiplist_remove(skiplist *t, int64_t key);
size_t skiplist_range(const skiplist *t, int64_t lo, int64_t hi,
                      int64_t *out_keys, int64_t *out_vals, size_t limit);
size_t skiplist_len(const skiplist *t);
size_t skiplist_height(const skiplist *t);
size_t skiplist_level_count(const skiplist *t, size_t level);
```

- `skiplist_get` returns `true` and stores the value in `*value` when the key is
  present; otherwise it returns `false` and leaves `*value` untouched.
- `skiplist_range` writes the i-th matching entry to `out_keys[i]` and
  `out_vals[i]` and returns the number of entries written (at most `limit`).
  The buffers hold at least `limit` elements.
- `skiplist_level_count` may be called with any level from 0 to
  `skiplist_height()` inclusive, including levels at or above your maximum
  height; it returns 0 for any level `>= skiplist_height()`.
- Allocation failure may be treated as fatal (`abort()`).

Build and run commands used by the benchmark:

```
cc -std=c17 -O3 -mcpu=native -flto -o driver *.c
./driver <case> <n> <reps> <warmup>
```
