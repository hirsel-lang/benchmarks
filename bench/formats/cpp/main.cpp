// The C++ side: bit packing with serialize, and SCALE by the shortest checked
// loop over the bytes. usage: formats <case> <dir> <rounds>
#include "serialize.h"
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <iterator>
#include <string>
#include <vector>

using u8 = uint8_t;
using u32 = uint32_t;
using u64 = uint64_t;

static std::vector<u8> load(const std::string &path) {
    std::ifstream in(path, std::ios::binary);
    if (!in) std::abort();
    return {std::istreambuf_iterator<char>(in), {}};
}

struct Input {
    const u8 *at, *end;
    void need(u64 n) const { if (u64(end - at) < n) std::abort(); }
    u8 byte() { need(1); return *at++; }
    u32 word() { need(4); u32 x; std::memcpy(&x, at, 4); at += 4; return x; }
    u64 compact() {
        need(1);
        u64 x = 0;
        switch (*at & 3) {
        case 0: return *at++ >> 2;
        case 1: { need(2); uint16_t v; std::memcpy(&v, at, 2); at += 2; x = v >> 2; if (x < 64) std::abort(); return x; }
        case 2: x = word() >> 2; if (x < 1 << 14) std::abort(); return x;
        }
        u64 n = (*at++ >> 2) + 4;
        if (n > 8) std::abort();
        need(n);
        std::memcpy(&x, at, n);
        at += n;
        if (at[-1] == 0 || x < 1 << 30) std::abort();
        return x;
    }
};

struct Record { u32 id; u64 amount; bool live; std::vector<u8> name; };

template <class F> static u64 timed(const char *name, u64 rounds, F body, u64 check = 0) {
    u64 got = 0;
    auto start = std::chrono::steady_clock::now();
    for (u64 i = 0; i < rounds; i++) got += body();
    u64 ns = std::chrono::duration_cast<std::chrono::nanoseconds>(std::chrono::steady_clock::now() - start).count();
    std::printf("{\"case\":\"%s\",\"rounds\":%lu,\"ns\":%lu,\"got\":\"%lu\",\"check\":\"%lu\"}\n", name, rounds, ns, got, check);
    return got;
}

int main(int argc, char **argv) {
    if (argc != 4) return 2;
    std::string name = argv[1], dir = argv[2];
    u64 rounds = std::strtoull(argv[3], nullptr, 10);
    if (name == "bits_write" || name == "bits_read") {
        auto raw = load(dir + "/noise");
        std::vector<u32> value, width;
        for (size_t i = 0; i + 8 <= raw.size(); i += 8) {
            u32 a, b;
            std::memcpy(&a, &raw[i], 4);
            std::memcpy(&b, &raw[i + 4], 4);
            u32 w = 1 + (a & 31);
            width.push_back(w);
            value.push_back(b >> (32 - w));
        }
        std::vector<u8> out((value.size() * 4 + 15) & ~7ull);
        auto write = [&] {
            serialize::BitWriter w(out.data(), (int)out.size());
            for (size_t i = 0; i < value.size(); i++) w.WriteBits(value[i], (int)width[i]);
            w.FlushBits();
            return (u64)w.GetBytesWritten();
        };
        u64 used = write(), check = 0;
        for (u64 i = 0; i < used; i++) check += out[i];
        if (name == "bits_write") return timed(argv[1], rounds, write, check), 0;
        timed(argv[1], rounds, [&] {
            serialize::BitReader r(out.data(), (int)used);
            u64 h = 0;
            for (u32 w : width) {
                if (r.WouldReadPastEnd((int)w)) std::abort();
                h += r.ReadBits((int)w);
            }
            return h;
        }, check);
        return 0;
    }
    auto data = load(dir + "/" + name.substr(6) + ".scale");
    Input start{data.data(), data.data() + data.size()};
    if (name == "scale_ints") {
        timed(argv[1], rounds, [&] {
            Input r = start;
            std::vector<u32> xs;
            for (u64 n = r.compact(); n; n--) xs.push_back(r.word());
            u64 h = 0;
            for (u32 x : xs) h += x;
            return h;
        });
    } else if (name == "scale_compact") {
        timed(argv[1], rounds, [&] {
            Input r = start;
            std::vector<u64> xs;
            for (u64 n = r.compact(); n; n--) xs.push_back(r.compact());
            u64 h = 0;
            for (u64 x : xs) h += x;
            return h;
        });
    } else if (name == "scale_records") {
        timed(argv[1], rounds, [&] {
            Input r = start;
            std::vector<Record> xs;
            for (u64 n = r.compact(); n; n--) {
                Record x;
                x.id = r.word();
                x.amount = r.compact();
                u8 live = r.byte();
                if (live > 1) std::abort();
                x.live = live;
                u64 len = r.compact();
                r.need(len);
                x.name.assign(r.at, r.at + len);
                r.at += len;
                xs.push_back(std::move(x));
            }
            u64 h = 0;
            for (auto &x : xs) h += x.id + x.amount + x.name.size() + x.live;
            return h;
        });
    } else return 2;
}
