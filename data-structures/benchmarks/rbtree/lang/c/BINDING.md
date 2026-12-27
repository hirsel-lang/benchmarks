# C binding

Write two files: `rbtree.h` and `rbtree.c` (C17). You may add more `.c`/`.h`
files; every `.c` file in the solution directory is compiled and linked.

`rbtree.h` must declare exactly this interface:

```c
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

typedef struct rbtree rbtree;

rbtree *rbtree_new(void);                 /* new empty tree */
void   rbtree_free(rbtree *t);            /* release all memory */

bool   rbtree_insert(rbtree *t, int64_t key, int64_t value);
bool   rbtree_get(const rbtree *t, int64_t key, int64_t *value);
bool   rbtree_remove(rbtree *t, int64_t key);
size_t rbtree_range(const rbtree *t, int64_t lo, int64_t hi,
                   int64_t *out_keys, int64_t *out_vals, size_t limit);
size_t rbtree_len(const rbtree *t);
size_t rbtree_height(const rbtree *t);
```

- `rbtree_get` returns `true` and stores the value in `*value` when the key is
  present; otherwise it returns `false` and leaves `*value` untouched.
- `rbtree_range` writes the i-th matching entry to `out_keys[i]` and
  `out_vals[i]` and returns the number of entries written (at most `limit`).
  The buffers hold at least `limit` elements.
- Allocation failure may be treated as fatal (`abort()`).

Build and run commands used by the benchmark:

```
cc -std=c17 -O3 -mcpu=native -flto -o driver *.c
./driver <case> <n> <reps> <warmup>
```
