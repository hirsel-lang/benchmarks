# C++ binding

Write `dlist.hpp` (C++20) defining `class DList` in the global namespace. You
may add `.cpp` files and further headers; every `.cpp` file in the solution
directory is compiled and linked.

```cpp
#include <cstddef>
#include <cstdint>
#include <optional>

class DList {
public:
    DList();                                   // new empty list
    ~DList();                                  // releases all memory

    std::uint64_t push_front(std::int64_t value);
    std::uint64_t push_back(std::int64_t value);
    std::uint64_t insert_before(std::uint64_t node, std::int64_t value);
    std::uint64_t insert_after(std::uint64_t node, std::int64_t value);
    std::int64_t remove(std::uint64_t node);
    std::optional<std::int64_t> pop_front();
    std::optional<std::int64_t> pop_back();
    void move_to_front(std::uint64_t node);

    std::uint64_t front() const;               // 0 if the list is empty
    std::uint64_t back() const;                // 0 if the list is empty
    std::uint64_t next(std::uint64_t node) const;   // 0 if node is the last
    std::uint64_t prev(std::uint64_t node) const;   // 0 if node is the first
    std::int64_t get(std::uint64_t node) const;
    std::size_t len() const;
};
```

- Handles are `std::uint64_t`; `0` is never a handle.
- The driver default-constructs the list and never copies or moves it.

Build and run commands used by the benchmark:

```
c++ -std=c++20 -O3 -mcpu=native -flto -o driver *.cpp
./driver <case> <n> <reps> <warmup>
```
