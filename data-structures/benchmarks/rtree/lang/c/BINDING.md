# C binding

Write two files: `rtree.h` and `rtree.c` (C17). You may add more `.c`/`.h`
files; every `.c` file in the solution directory is compiled and linked.

`rtree.h` must declare exactly this interface:

```c
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

typedef struct rtree rtree;

rtree *rtree_new(void);                   /* new empty tree */
void   rtree_free(rtree *t);              /* release all memory */

void   rtree_insert(rtree *t, int32_t x0, int32_t y0, int32_t x1, int32_t y1, int32_t id);
bool   rtree_remove(rtree *t, int32_t x0, int32_t y0, int32_t x1, int32_t y1, int32_t id);
size_t rtree_search(const rtree *t, int32_t x0, int32_t y0, int32_t x1, int32_t y1,
                    int32_t *out_ids, size_t cap);
size_t rtree_nearest(rtree *t, int32_t x, int32_t y, size_t k, int32_t *out_ids);
size_t rtree_len(const rtree *t);
size_t rtree_height(const rtree *t);
size_t rtree_node_count(const rtree *t);
```

- Coordinates and ids are `int32_t`, always within the ranges of the
  specification (coordinates in `[0, 2^20)`, ids in `[0, 2^31)`).
- `rtree_search` returns the total number of matches and writes the ids of
  the first `min(total, cap)` it finds to `out_ids`, which holds at least
  `cap` elements.
- `rtree_nearest` writes `min(k, rtree_len(t))` ids to `out_ids`, which holds
  at least `k` elements, and returns how many it wrote. It takes a non-`const`
  tree so that it may keep scratch space (such as its candidate queue) in it.
- Allocation failure may be treated as fatal (`abort()`).

Build and run commands used by the benchmark:

```
cc -std=c17 -O3 -mcpu=native -flto -o driver *.c
./driver <case> <n> <reps> <warmup>
```
