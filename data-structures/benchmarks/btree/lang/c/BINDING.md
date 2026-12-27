# C binding

Write two files: `btree.h` and `btree.c` (C17). You may add more `.c`/`.h`
files; every `.c` file in the solution directory is compiled and linked.

`btree.h` must declare exactly this interface:

```c
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

typedef struct btree btree;

btree *btree_new(void);                 /* new empty tree */
void   btree_free(btree *t);            /* release all memory */

bool   btree_insert(btree *t, int64_t key, int64_t value);
bool   btree_get(const btree *t, int64_t key, int64_t *value);
bool   btree_remove(btree *t, int64_t key);
size_t btree_range(const btree *t, int64_t lo, int64_t hi,
                   int64_t *out_keys, int64_t *out_vals, size_t limit);
size_t btree_len(const btree *t);
size_t btree_height(const btree *t);
```

- `btree_get` returns `true` and stores the value in `*value` when the key is
  present; otherwise it returns `false` and leaves `*value` untouched.
- `btree_range` writes the i-th matching entry to `out_keys[i]` and
  `out_vals[i]` and returns the number of entries written (at most `limit`).
  The buffers hold at least `limit` elements.
- Allocation failure may be treated as fatal (`abort()`).

Build and run commands used by the benchmark:

```
cc -std=c17 -O3 -mcpu=native -flto -o driver *.c
./driver <case> <n> <reps> <warmup>
```
