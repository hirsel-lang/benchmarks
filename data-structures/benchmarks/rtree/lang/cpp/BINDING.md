# C++ binding

Write `rtree.hpp` (C++20) defining `class RTree` in the global namespace. You
may add `.cpp` files and further headers; every `.cpp` file in the solution
directory is compiled and linked.

```cpp
#include <cstddef>
#include <cstdint>

class RTree {
public:
    RTree();                                    // new empty tree
    ~RTree();                                   // releases all memory

    void insert(std::int32_t x0, std::int32_t y0, std::int32_t x1, std::int32_t y1,
                std::int32_t id);
    bool remove(std::int32_t x0, std::int32_t y0, std::int32_t x1, std::int32_t y1,
                std::int32_t id);
    std::size_t search(std::int32_t x0, std::int32_t y0, std::int32_t x1, std::int32_t y1,
                       std::int32_t* out_ids, std::size_t cap) const;
    std::size_t nearest(std::int32_t x, std::int32_t y, std::size_t k,
                        std::int32_t* out_ids) const;
    std::size_t len() const;
    std::size_t height() const;
    std::size_t node_count() const;
};
```

- Coordinates and ids are `std::int32_t`, always within the ranges of the
  specification (coordinates in `[0, 2^20)`, ids in `[0, 2^31)`).
- `search` returns the total number of matches and writes the ids of the
  first `min(total, cap)` it finds to `out_ids`, which holds at least `cap`
  elements.
- `nearest` writes `min(k, len())` ids to `out_ids`, which holds at least `k`
  elements, and returns how many it wrote.
- `search` and `nearest` are `const`; scratch space they reuse between calls
  may be declared `mutable`.
- The driver default-constructs the tree and never copies or moves it.

Build and run commands used by the benchmark:

```
c++ -std=c++20 -O3 -mcpu=native -flto -o driver *.cpp
./driver <case> <n> <reps> <warmup>
```
