# C++ binding

Write `radix.hpp` (C++20) defining `struct Match` and `class RadixTree` in
the global namespace. You may add `.cpp` files and further headers; every
`.cpp` file in the solution directory is compiled and linked.

```cpp
#include <cstddef>
#include <cstdint>
#include <optional>
#include <span>

struct Match {
    std::size_t length;    // length in bytes of the longest stored prefix
    std::int64_t value;    // its value
};

class RadixTree {
public:
    RadixTree();                                // new empty tree
    ~RadixTree();                               // releases all memory

    bool insert(std::span<const std::uint8_t> key, std::int64_t value);
    std::optional<std::int64_t> get(std::span<const std::uint8_t> key) const;
    bool remove(std::span<const std::uint8_t> key);
    std::optional<Match> longest_prefix(std::span<const std::uint8_t> key) const;
    std::size_t prefix_count(std::span<const std::uint8_t> prefix) const;
    std::size_t prefix_values(std::span<const std::uint8_t> prefix,
                              std::int64_t* out_values, std::size_t limit) const;
    std::size_t len() const;
    std::size_t node_count() const;
    std::size_t height() const;
};
```

- A key or prefix is a `std::span<const std::uint8_t>` into a buffer that
  belongs to the driver (all of a workload's keys sit in one contiguous
  buffer). It is valid only during the call and at most 255 bytes long. Its
  `data()` may be a null pointer when its size is 0. Copy what you keep.
- `prefix_values` writes the i-th value, in key order, to `out_values[i]` and
  returns the number written (at most `limit`). The buffer holds at least
  `limit` values.
- `Match` must have exactly the two public members shown, in that order.
- The driver default-constructs the tree and never copies or moves it.

Build and run commands used by the benchmark:

```
c++ -std=c++20 -O3 -mcpu=native -flto -o driver *.cpp
./driver <case> <n> <reps> <warmup>
```
