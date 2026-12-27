# C++ binding

Write `hashmap.hpp` (C++20) defining `class HashMap` in the global namespace.
You may add `.cpp` files and further headers; every `.cpp` file in the
solution directory is compiled and linked.

```cpp
#include <cstddef>
#include <cstdint>
#include <optional>

class HashMap {
public:
    HashMap();                                 // new empty map, capacity 16
    ~HashMap();                                // releases all memory

    bool insert(std::int64_t key, std::int64_t value);
    std::optional<std::int64_t> get(std::int64_t key) const;
    bool remove(std::int64_t key);
    std::size_t scan(std::int64_t* out_keys, std::int64_t* out_vals) const;
    std::size_t len() const;
    std::size_t capacity() const;
};
```

- `scan` writes the i-th entry it visits to `out_keys[i]` and `out_vals[i]`
  and returns the number of entries written, which is `len()`. The buffers
  hold at least that many elements.
- The driver default-constructs the map and never copies or moves it.

Build and run commands used by the benchmark:

```
c++ -std=c++20 -O3 -mcpu=native -flto -o driver *.cpp
./driver <case> <n> <reps> <warmup>
```
