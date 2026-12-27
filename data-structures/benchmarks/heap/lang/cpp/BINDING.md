# C++ binding

Write `heap.hpp` (C++20) defining `struct Entry` and `class Heap` in the
global namespace. You may add `.cpp` files and further headers; every `.cpp`
file in the solution directory is compiled and linked.

```cpp
#include <cstddef>
#include <cstdint>
#include <optional>

struct Entry {
    std::int64_t key;
    std::int64_t value;
};

class Heap {
public:
    Heap();                                    // new empty heap
    Heap(const std::int64_t* keys, const std::int64_t* values, std::size_t count);  // build
    ~Heap();                                   // releases all memory

    void push(std::int64_t key, std::int64_t value);
    std::optional<Entry> peek() const;
    std::optional<Entry> pop();
    std::optional<Entry> replace(std::int64_t key, std::int64_t value);
    Entry push_pop(std::int64_t key, std::int64_t value);
    std::size_t len() const;
    Entry slot(std::size_t i) const;
};
```

- The three-argument constructor is the specification's `build`: it creates a
  heap of the `count` entries `(keys[i], values[i])`. `count` may be 0. The
  input arrays belong to the caller and must not be modified or kept.
- `Entry` must have exactly the two public members shown, in that order.
- The driver never copies or moves a heap.

Build and run commands used by the benchmark:

```
c++ -std=c++20 -O3 -mcpu=native -flto -o driver *.cpp
./driver <case> <n> <reps> <warmup>
```
