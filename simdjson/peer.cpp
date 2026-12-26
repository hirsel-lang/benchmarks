#include <simdjson.h>
#include <chrono>
#include <cstring>
#include <fstream>
#include <iostream>

using namespace simdjson;
using Clock = std::chrono::steady_clock;

uint64_t mix(uint64_t h, uint64_t x) {
    return (h ^ x) * 1099511628211ULL;
}

uint64_t word(uint64_t h, std::string_view s) {
    h = mix(h, s.size());
    for (unsigned char c : s) h = mix(h, c);
    return h;
}

uint64_t walk(dom::element x, uint64_t h) {
    using T = dom::element_type;
    switch (x.type()) {
        case T::NULL_VALUE: return mix(h, 1);
        case T::BOOL: return mix(h, x.get_bool().value() ? 3 : 2);
        case T::UINT64: return mix(mix(h, 4), x.get_uint64().value());
        case T::INT64: {
            auto n = x.get_int64().value();
            return mix(mix(h, n < 0 ? 5 : 4), n);
        }
        case T::DOUBLE: {
            double n = x.get_double().value();
            uint64_t bits;
            std::memcpy(&bits, &n, sizeof bits);
            return mix(mix(h, 6), bits);
        }
        case T::STRING: return word(mix(h, 7), x.get_string().value());
        case T::ARRAY:
            h = mix(h, 8);
            for (auto item : dom::array(x)) h = walk(item, h);
            return mix(h, 9);
        case T::OBJECT:
            h = mix(h, 10);
            for (auto item : dom::object(x)) h = walk(item.value, word(h, item.key));
            return mix(h, 11);
    }
    std::abort();
}

auto ns(Clock::duration d) {
    return std::chrono::duration_cast<std::chrono::nanoseconds>(d).count();
}

int main() {
    for (std::string name : {"canada", "twitter", "citm_catalog"}) {
        auto path = "target/" + name;
        auto input = padded_string::load(path + ".json").value();
        dom::parser parser;
        auto a = Clock::now();
        auto doc = parser.parse(input).value();
        auto b = Clock::now();
        auto hash = walk(doc, 14695981039346656037ULL);
        auto c = Clock::now();
        auto encoded = simdjson::to_string(doc);
        auto d = Clock::now();
        std::ofstream(path + ".peer.json") << encoded;
        for (auto suffix : {".hirsel.json", ".peer.json"}) {
            auto decoded = parser.load(path + suffix).value();
            if (simdjson::to_string(decoded) != encoded) {
                std::cerr << name << suffix << " round trip differs\n";
                return 1;
            }
        }
        std::cout << name << ' ' << input.size() << ' ' << hash << ' '
                  << ns(b-a) << ' ' << ns(c-b) << ' ' << ns(d-c) << ' ' << encoded.size() << '\n';
    }
}
