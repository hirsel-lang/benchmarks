# C binding

Write two files: `dlist.h` and `dlist.c` (C17). You may add more `.c`/`.h`
files; every `.c` file in the solution directory is compiled and linked.

`dlist.h` must declare exactly this interface:

```c
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

typedef struct dlist dlist;

dlist   *dlist_new(void);                 /* new empty list */
void     dlist_free(dlist *l);            /* release all memory */

uint64_t dlist_push_front(dlist *l, int64_t value);
uint64_t dlist_push_back(dlist *l, int64_t value);
uint64_t dlist_insert_before(dlist *l, uint64_t node, int64_t value);
uint64_t dlist_insert_after(dlist *l, uint64_t node, int64_t value);
int64_t  dlist_remove(dlist *l, uint64_t node);
bool     dlist_pop_front(dlist *l, int64_t *value);
bool     dlist_pop_back(dlist *l, int64_t *value);
void     dlist_move_to_front(dlist *l, uint64_t node);

uint64_t dlist_front(const dlist *l);                /* 0 if the list is empty */
uint64_t dlist_back(const dlist *l);                 /* 0 if the list is empty */
uint64_t dlist_next(const dlist *l, uint64_t node);  /* 0 if node is the last */
uint64_t dlist_prev(const dlist *l, uint64_t node);  /* 0 if node is the first */
int64_t  dlist_get(const dlist *l, uint64_t node);
size_t   dlist_len(const dlist *l);
```

- Handles are `uint64_t`; `0` is never a handle.
- `dlist_pop_front` and `dlist_pop_back` return `true` and store the removed
  value in `*value` when the list is not empty; otherwise they return `false`
  and leave `*value` untouched.
- Allocation failure may be treated as fatal (`abort()`).

Build and run commands used by the benchmark:

```
cc -std=c17 -O3 -mcpu=native -flto -o driver *.c
./driver <case> <n> <reps> <warmup>
```
