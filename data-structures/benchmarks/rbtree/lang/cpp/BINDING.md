# C++ binding

Write `rbtree.hpp` (C++20) defining `class RBTree` in the global namespace. You
may add `.cpp` files and further headers; every `.cpp` file in the solution
directory is compiled and linked.

```cpp
#include <cstddef>
#include <cstdint>
#include <optional>

class RBTree {
public:
    RBTree();                                   // new empty tree
    ~RBTree();                                  // releases all memory

    bool insert(std::int64_t key, std::int64_t value);
    std::optional<std::int64_t> get(std::int64_t key) const;
    bool remove(std::int64_t key);
    std::size_t range(std::int64_t lo, std::int64_t hi,
                      std::int64_t* out_keys, std::int64_t* out_vals,
                      std::size_t limit) const;
    std::size_t len() const;
    std::size_t height() const;
};
```

- `range` writes the i-th matching entry to `out_keys[i]` and `out_vals[i]`
  and returns the number of entries written (at most `limit`). The buffers
  hold at least `limit` elements.
- The driver default-constructs the tree and never copies or moves it.

Build and run commands used by the benchmark:

```
c++ -std=c++20 -O3 -mcpu=native -flto -o driver *.cpp
./driver <case> <n> <reps> <warmup>
```
