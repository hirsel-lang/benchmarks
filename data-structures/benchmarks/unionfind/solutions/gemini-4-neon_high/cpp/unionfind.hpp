#pragma once

#include <cstddef>
#include <cstdint>
#include <cstring>
#include <new>

class UnionFind {
public:
    explicit UnionFind(std::uint32_t n)
        : data_(nullptr), len_(n), sets_(n) {
        if (n > 0) {
            const std::size_t bytes = static_cast<std::size_t>(n) * sizeof(std::int32_t);
            data_ = static_cast<std::int32_t*>(::operator new(bytes, std::align_val_t{kAlign}));
            std::memset(data_, 0xFF, bytes);
        }
    }

    ~UnionFind() {
        if (data_ != nullptr) {
            const std::size_t bytes = len_ * sizeof(std::int32_t);
            ::operator delete(data_, bytes, std::align_val_t{kAlign});
        }
    }

    UnionFind(const UnionFind&) = delete;
    UnionFind& operator=(const UnionFind&) = delete;

    std::uint32_t find(std::uint32_t x) {
        std::int32_t* __restrict d = data_;
        const std::int32_t p = d[x];
        const std::uint32_t r = (p < 0) ? x : static_cast<std::uint32_t>(p);
        const std::int32_t gp = d[r];
        if (gp < 0) [[likely]] {
            return r;
        }
        return find_slow(d, x, r, static_cast<std::uint32_t>(gp));
    }

    bool unite(std::uint32_t a, std::uint32_t b) {
        std::int32_t* __restrict d = data_;
        const std::int32_t pa = d[a];
        const std::int32_t pb = d[b];
        std::uint32_t ra = (pa < 0) ? a : static_cast<std::uint32_t>(pa);
        std::uint32_t rb = (pb < 0) ? b : static_cast<std::uint32_t>(pb);
        std::int32_t sa = d[ra];
        std::int32_t sb = d[rb];
        if ((sa & sb) >= 0) [[unlikely]] {
            if (sa >= 0) {
                ra = find_slow(d, a, ra, static_cast<std::uint32_t>(sa));
                sa = d[ra];
            }
            if (sb >= 0) {
                rb = find_slow(d, b, rb, static_cast<std::uint32_t>(sb));
                sb = d[rb];
            }
        }
        if (ra == rb) {
            return false;
        }
        const bool swap_ab = (sa > sb);
        const std::uint32_t big = swap_ab ? rb : ra;
        const std::uint32_t small = swap_ab ? ra : rb;
        d[big] = sa + sb;
        d[small] = static_cast<std::int32_t>(big);
        --sets_;
        return true;
    }

    bool connected(std::uint32_t a, std::uint32_t b) {
        std::int32_t* __restrict d = data_;
        const std::int32_t pa = d[a];
        const std::int32_t pb = d[b];
        std::uint32_t ra = (pa < 0) ? a : static_cast<std::uint32_t>(pa);
        std::uint32_t rb = (pb < 0) ? b : static_cast<std::uint32_t>(pb);
        const std::int32_t sa = d[ra];
        const std::int32_t sb = d[rb];
        if ((sa & sb) >= 0) [[unlikely]] {
            if (sa >= 0) {
                ra = find_slow(d, a, ra, static_cast<std::uint32_t>(sa));
            }
            if (sb >= 0) {
                rb = find_slow(d, b, rb, static_cast<std::uint32_t>(sb));
            }
        }
        return ra == rb;
    }

    std::uint32_t set_size(std::uint32_t x) {
        std::int32_t* __restrict d = data_;
        const std::int32_t p = d[x];
        std::uint32_t r = (p < 0) ? x : static_cast<std::uint32_t>(p);
        std::int32_t s = d[r];
        if (s >= 0) [[unlikely]] {
            r = find_slow(d, x, r, static_cast<std::uint32_t>(s));
            s = d[r];
        }
        return static_cast<std::uint32_t>(-s);
    }

    std::uint32_t sets() const {
        return static_cast<std::uint32_t>(sets_);
    }

    std::uint32_t len() const {
        return static_cast<std::uint32_t>(len_);
    }

    std::uint32_t parent(std::uint32_t x) const {
        const std::int32_t p = data_[x];
        return (p < 0) ? x : static_cast<std::uint32_t>(p);
    }

private:
    static constexpr std::size_t kAlign = 128;

    [[gnu::noinline]] static std::uint32_t find_slow(std::int32_t* __restrict d,
                                                     std::uint32_t x,
                                                     std::uint32_t p,
                                                     std::uint32_t gp) noexcept {
        const std::int32_t ggp = d[gp];
        if (ggp < 0) {
            d[x] = static_cast<std::int32_t>(gp);
            return gp;
        }
        const std::uint32_t r = static_cast<std::uint32_t>(ggp);
        const std::int32_t nxt = d[r];
        if (nxt < 0) {
            d[x] = static_cast<std::int32_t>(r);
            d[p] = static_cast<std::int32_t>(r);
            return r;
        }
        std::uint32_t root = static_cast<std::uint32_t>(nxt);
        std::int32_t v = d[root];
        while (v >= 0) {
            root = static_cast<std::uint32_t>(v);
            v = d[root];
        }
        const std::int32_t root_val = static_cast<std::int32_t>(root);
        d[x] = root_val;
        d[p] = root_val;
        d[gp] = root_val;
        std::uint32_t cur = r;
        std::uint32_t next_node = static_cast<std::uint32_t>(nxt);
        while (next_node != root) {
            d[cur] = root_val;
            cur = next_node;
            next_node = static_cast<std::uint32_t>(d[cur]);
        }
        return root;
    }

    std::int32_t* __restrict data_;
    std::size_t len_;
    std::size_t sets_;
};
