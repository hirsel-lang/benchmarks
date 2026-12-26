#include <algorithm>
#include <array>
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <ctime>
#include <cstring>
#include <openssl/sha.h>
#include <vector>

using U = uint64_t;
constexpr U events = 10000000;
struct Order {
    U price, qty, prev, next;
};
struct Level {
    U head, tail, depth;
};

struct Book {
    std::vector<Order> orders = std::vector<Order>(65537);
    std::array<Level, 128> levels{};
    U masks[2]{}, trades = 0, volume = 0;

    void add(U id, U p, U qty) {
        auto &l = levels[p];
        orders[id] = {p, qty, l.tail, 0};
        if (l.tail) orders[l.tail].next = id;
        else {
            l.head = id;
            masks[p / 64] |= U(1) << (p % 64);
        }
        l.tail = id;
        l.depth += qty;
    }

    void remove(U id) {
        auto &o = orders[id];
        auto &l = levels[o.price];
        if (o.prev) orders[o.prev].next = o.next;
        else l.head = o.next;
        if (o.next) orders[o.next].prev = o.prev;
        else l.tail = o.prev;
        l.depth -= o.qty;
        if (!l.depth) masks[o.price / 64] &= ~(U(1) << (o.price % 64));
        o.qty = 0;
    }

    void sweep(U side, U limit, U left) {
        while (left && masks[side]) {
            U tick = __builtin_ctzll(masks[side]);
            if (tick > limit) return;
            auto &l = levels[side * 64 + tick];
            auto &o = orders[l.head];
            U fill = std::min(o.qty, left);
            ++trades;
            volume += fill;
            left -= fill;
            if (fill == o.qty) remove(l.head);
            else {
                o.qty -= fill;
                l.depth -= fill;
            }
        }
    }

    void event(U x) {
        if (!(x & 7)) return sweep((x >> 3) & 1, (x >> 4) & 63, 1 + ((x >> 10) & 255));
        U id = 1 + ((x >> 16) & 65535), qty = 1 + ((x >> 32) & 127);
        U tick = std::min((x >> 40) & 63, (x >> 46) & 63);
        const auto old = orders[id];
        if (!old.qty) return add(id, ((x >> 52) & 64) + tick, qty);
        if (!(x & 8)) return remove(id);
        U p = x & 16 ? (old.price & 64) + tick : old.price;
        if (p == old.price && qty <= old.qty) {
            levels[p].depth -= old.qty - qty;
            orders[id].qty = qty;
        } else {
            remove(id);
            add(id, p, qty);
        }
    }

    void print_digest() const {
        std::vector<unsigned char> data;
        auto put = [&](U x) {
            for (int i = 0; i < 8; ++i) data.push_back(x >> (8 * i));
        };
        for (U p = 0; p < levels.size(); ++p) {
            put(p);
            put(levels[p].depth);
            for (U id = levels[p].head; id; id = orders[id].next) {
                put(id);
                put(orders[id].qty);
            }
            put(0);
        }
        unsigned char hash[SHA256_DIGEST_LENGTH];
        SHA256(data.data(), data.size(), hash);
        printf("%lu %lu ", trades, volume);
        for (auto v : hash) printf("%02x", v);
    }
};

U now() {
    timespec t;
    int status = clock_gettime(CLOCK_MONOTONIC, &t);
    assert(status == 0);
    return U(t.tv_sec) * 1000000000 + t.tv_nsec;
}

void explain(const std::vector<U> &samples) {
    auto ranked = samples;
    std::sort(ranked.begin(), ranked.end());
    U threshold = ranked[9998999], x = 4141, total[5]{}, slow[5]{};
    Book b;
    for (U t : samples) {
        x = x * 6364136223846793005ULL + 1442695040888963407ULL;
        U word = x ^ (x >> 27), trades = b.trades;
        bool present = b.orders[1 + ((word >> 16) & 65535)].qty != 0;
        b.event(word);
        U bucket = !(word & 7) ? 3 + (b.trades - trades >= 2)
                               : !present ? 0 : (word & 8) ? 2 : 1;
        ++total[bucket];
        slow[bucket] += t >= threshold;
    }
    printf(" %lu", threshold);
    for (U k = 0; k < 5; ++k) printf(" %lu %lu", total[k], slow[k]);
}

int main(int argc, char **argv) {
    bool diagnostic = argc > 1 && !strcmp(argv[1], "diagnose");
    bool timed = argc == 1 || diagnostic;
    bool calibration = !timed && !strcmp(argv[1], "clock");
    bool measure = timed || strcmp(argv[1], "check");
    Book book;
    std::vector<U> samples;
    samples.reserve(events);
    U x = 4141, start = measure ? now() : 0;
    for (U i = 0; i < events; ++i) {
        x = x * 6364136223846793005ULL + 1442695040888963407ULL;
        U word = x ^ (x >> 27);
        if (timed || calibration) {
            U before = now();
            if (timed) book.event(word);
            samples.push_back(now() - before);
        } else book.event(word);
    }
    U elapsed = measure ? now() - start : 0;
    book.print_digest();
    if (measure) printf(" %lu", elapsed);
    if (diagnostic) explain(samples);
    else if (timed || calibration) {
        std::sort(samples.begin(), samples.end());
        printf(" %lu %lu %lu %lu", samples[4999999], samples[9899999],
               samples[9989999], samples[9998999]);
    }
    puts("");
}
