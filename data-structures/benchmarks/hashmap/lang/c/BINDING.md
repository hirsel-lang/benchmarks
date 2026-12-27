# C binding

Write two files: `hashmap.h` and `hashmap.c` (C17). You may add more `.c`/`.h`
files; every `.c` file in the solution directory is compiled and linked.

`hashmap.h` must declare exactly this interface:

```c
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

typedef struct hashmap hashmap;

hashmap *hashmap_new(void);             /* new empty map, capacity 16 */
void     hashmap_free(hashmap *m);      /* release all memory */

bool   hashmap_insert(hashmap *m, int64_t key, int64_t value);
bool   hashmap_get(const hashmap *m, int64_t key, int64_t *value);
bool   hashmap_remove(hashmap *m, int64_t key);
size_t hashmap_scan(const hashmap *m, int64_t *out_keys, int64_t *out_vals);
size_t hashmap_len(const hashmap *m);
size_t hashmap_capacity(const hashmap *m);
```

- `hashmap_get` returns `true` and stores the value in `*value` when the key
  is present; otherwise it returns `false` and leaves `*value` untouched.
- `hashmap_scan` writes the i-th entry it visits to `out_keys[i]` and
  `out_vals[i]` and returns the number of entries written, which is
  `hashmap_len(m)`. The buffers hold at least that many elements.
- Allocation failure may be treated as fatal (`abort()`).

Build and run commands used by the benchmark:

```
cc -std=c17 -O3 -mcpu=native -flto -o driver *.c
./driver <case> <n> <reps> <warmup>
```
