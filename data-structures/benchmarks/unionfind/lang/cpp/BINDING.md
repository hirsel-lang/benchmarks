# C++ binding

Write `unionfind.hpp` (C++20) defining `class UnionFind` in the global
namespace. You may add `.cpp` files and further headers; every `.cpp` file in
the solution directory is compiled and linked.

```cpp
#include <cstddef>
#include <cstdint>

class UnionFind {
public:
    explicit UnionFind(std::uint32_t n);       // new(n): elements 0 .. n-1, n may be 0
    ~UnionFind();                              // releases all memory

    std::uint32_t find(std::uint32_t x);
    bool unite(std::uint32_t a, std::uint32_t b);       // the specification's union
    bool connected(std::uint32_t a, std::uint32_t b);
    std::uint32_t set_size(std::uint32_t x);
    std::uint32_t sets() const;
    std::uint32_t len() const;
    std::uint32_t parent(std::uint32_t x) const;
};
```

- Elements and counts are `std::uint32_t`; `n` is less than 2^31.
- `unite` is the specification's `union` (`union` is a C++ keyword).
- `find`, `unite`, `connected` and `set_size` may shorten paths, so they are
  not `const`; `parent` must not change anything.
- The driver never copies or moves a structure.

Build and run commands used by the benchmark:

```
c++ -std=c++20 -O3 -mcpu=native -flto -o driver *.cpp
./driver <case> <n> <reps> <warmup>
```
