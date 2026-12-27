# C++ binding

Write `skiplist.hpp` (C++20) defining `class SkipList` in the global namespace.
You may add `.cpp` files and further headers; every `.cpp` file in the solution
directory is compiled and linked.

```cpp
#include <cstddef>
#include <cstdint>
#include <optional>

class SkipList {
public:
    SkipList();                                 // new empty list
    ~SkipList();                                // releases all memory

    bool insert(std::int64_t key, std::int64_t value);
    std::optional<std::int64_t> get(std::int64_t key) const;
    bool remove(std::int64_t key);
    std::size_t range(std::int64_t lo, std::int64_t hi,
                      std::int64_t* out_keys, std::int64_t* out_vals,
                      std::size_t limit) const;
    std::size_t len() const;
    std::size_t height() const;
    std::size_t level_count(std::size_t level) const;
};
```

- `range` writes the i-th matching entry to `out_keys[i]` and `out_vals[i]`
  and returns the number of entries written (at most `limit`). The buffers
  hold at least `limit` elements.
- `level_count` may be called with any `level` from 0 to `height()` inclusive,
  including levels at or above your maximum height; it returns 0 for any
  `level >= height()`.
- The driver default-constructs the list and never copies or moves it.

Build and run commands used by the benchmark:

```
c++ -std=c++20 -O3 -mcpu=native -flto -o driver *.cpp
./driver <case> <n> <reps> <warmup>
```
