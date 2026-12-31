#include <duckdb.h>
#include <fcntl.h>
#include <unistd.h>

#include <array>
#include <cerrno>
#include <charconv>
#include <chrono>
#include <fstream>
#include <iostream>
#include <memory>
#include <sstream>
#include <stdexcept>
#include <string>
#include <string_view>

namespace {

using Clock = std::chrono::steady_clock;
constexpr int count = 43;
constexpr auto sql_digest = "274ffe1c4f83baad2fc177bbb6773bbdab0db779faeb2970de8cc531292a5dc6";

std::string literal(std::string_view value) {
    std::string sql = "'";
    for (char c : value) {
        if (c == '\0') throw std::runtime_error("NUL in SQL literal");
        if (c == '\'') sql += '\'';
        sql += c;
    }
    return sql + "'";
}

int positive(std::string_view value) {
    int n = 0;
    const auto end = value.data() + value.size();
    const auto result = std::from_chars(value.data(), end, n);
    if (result.ec != std::errc{} || result.ptr != end || n < 1)
        throw std::runtime_error("expected a positive integer");
    return n;
}

struct Database {
    Database() = default;
    Database(const Database &) = delete;
    Database &operator=(const Database &) = delete;
    duckdb_config config = nullptr;
    duckdb_database db = nullptr;
    duckdb_connection con = nullptr;
    ~Database() {
        if (con) duckdb_disconnect(&con);
        if (db) duckdb_close(&db);
        if (config) duckdb_destroy_config(&config);
    }

    void open(int threads, const char *memory, const char *spill) {
        if (duckdb_create_config(&config) ||
            duckdb_set_config(config, "threads", std::to_string(threads).c_str()) ||
            duckdb_set_config(config, "memory_limit", memory) ||
            duckdb_set_config(config, "max_temp_directory_size", spill))
            throw std::runtime_error("DuckDB configuration failed");
        char *error = nullptr;
        if (duckdb_open_ext(nullptr, &db, config, &error)) {
            std::string message = error ? error : "opening DuckDB failed";
            duckdb_free(error);
            throw std::runtime_error(message);
        }
        if (duckdb_connect(db, &con)) throw std::runtime_error("connecting to DuckDB failed");
    }
};

struct Chunk {
    duckdb_data_chunk chunk;
    ~Chunk() { duckdb_destroy_data_chunk(&chunk); }
};

template<class T> T get(duckdb_vector v, idx_t row) {
    return static_cast<const T *>(duckdb_vector_get_data(v))[row];
}

void append(std::string &out, duckdb_type type, duckdb_vector v, idx_t row) {
    auto validity = duckdb_vector_get_validity(v);
    if (validity && !duckdb_validity_row_is_valid(validity, row)) {
        out += "NULL";
        return;
    }
    switch (type) {
    case DUCKDB_TYPE_VARCHAR: {
        constexpr auto digits = "0123456789ABCDEF";
        auto text = get<duckdb_string_t>(v, row);
        std::string_view bytes(duckdb_string_t_data(&text), duckdb_string_t_length(text));
        for (unsigned char c : bytes) {
            out += digits[c >> 4];
            out += digits[c & 15];
        }
        break;
    }
    case DUCKDB_TYPE_DATE:
        out += std::to_string(get<duckdb_date>(v, row).days);
        break;
    case DUCKDB_TYPE_TIMESTAMP:
        out += std::to_string(get<duckdb_timestamp>(v, row).micros / 1000000);
        break;
    case DUCKDB_TYPE_TINYINT: out += std::to_string(get<int8_t>(v, row)); break;
    case DUCKDB_TYPE_SMALLINT: out += std::to_string(get<int16_t>(v, row)); break;
    case DUCKDB_TYPE_INTEGER: out += std::to_string(get<int32_t>(v, row)); break;
    case DUCKDB_TYPE_BIGINT: out += std::to_string(get<int64_t>(v, row)); break;
    case DUCKDB_TYPE_UTINYINT: out += std::to_string(get<uint8_t>(v, row)); break;
    case DUCKDB_TYPE_USMALLINT: out += std::to_string(get<uint16_t>(v, row)); break;
    case DUCKDB_TYPE_UINTEGER: out += std::to_string(get<uint32_t>(v, row)); break;
    case DUCKDB_TYPE_UBIGINT: out += std::to_string(get<uint64_t>(v, row)); break;
    case DUCKDB_TYPE_HUGEINT: {
        auto val = duckdb_create_hugeint(get<duckdb_hugeint>(v, row));
        std::unique_ptr<char, decltype(&duckdb_free)> text(duckdb_get_varchar(val), duckdb_free);
        duckdb_destroy_value(&val);
        if (!text) throw std::runtime_error("could not render 128-bit sum");
        out += text.get();
        break;
    }
    default: throw std::runtime_error("unexpected result column type");
    }
}

struct Result {
    duckdb_result result{};
    Result(duckdb_connection con, const std::string &sql) {
        if (duckdb_query(con, sql.c_str(), &result)) {
            const char *error = duckdb_result_error(&result);
            std::string message = error ? error : "DuckDB query failed";
            duckdb_destroy_result(&result);
            throw std::runtime_error(message);
        }
    }
    ~Result() { duckdb_destroy_result(&result); }
    Result(const Result &) = delete;
    Result &operator=(const Result &) = delete;

    std::string answer(int id) {
        const bool scalar = id <= 7 || id == 21 || id == 30;
        const auto cols = duckdb_column_count(&result);
        std::string out;
        idx_t rows = 0;
        while (auto chunk = duckdb_fetch_chunk(result)) {
            Chunk release{chunk};
            const auto n = duckdb_data_chunk_get_size(chunk);
            for (idx_t row = 0; row < n; ++row) {
                for (idx_t col = 0; col < cols; ++col) {
                    append(out, duckdb_column_type(&result, col),
                           duckdb_data_chunk_get_vector(chunk, col), row);
                    if (!scalar || col + 1 < cols) out += '|';
                }
            }
            rows += n;
        }
        if (auto error = duckdb_result_error(&result)) throw std::runtime_error(error);
        if (scalar && rows != 1) throw std::runtime_error("expected exactly one row");
        return out;
    }
};

void replace(std::string &text, std::string_view before, std::string_view after) {
    auto pos = text.find(before);
    if (pos == std::string::npos) throw std::runtime_error("unexpected ClickBench query");
    do {
        text.replace(pos, before.size(), after);
        pos = text.find(before, pos + after.size());
    } while (pos != std::string::npos);
}

std::string adapt(int id, std::string sql) {
    switch (id) {
    case 3: case 10: case 31: case 32: case 33:
        replace(sql, "AVG(", "SUM(");
        break;
    case 4:
        replace(sql, "AVG(UserID)", "SUM(UserID), COUNT(*)");
        break;
    case 18:
        replace(sql, " LIMIT", " ORDER BY 1, 2 LIMIT");
        break;
    case 24:
        replace(sql, " LIMIT", ", * LIMIT");
        break;
    case 25:
        replace(sql, " LIMIT", ", SearchPhrase LIMIT");
        break;
    case 28: case 29:
        replace(sql, "AVG(", "SUM(");
        replace(sql, "ORDER BY l DESC", "ORDER BY (l * 18446744073709551616::HUGEINT) // COUNT(*) DESC");
        break;
    case 30:
        replace(sql, "ResolutionWidth +", "ResolutionWidth::BIGINT +");
        break;
    case 36:
        replace(sql, "ClientIP -", "ClientIP::BIGINT -");
        break;
    }
    if (sql.find(" DESC") != std::string::npos) {
        int keys = 1;
        switch (id) {
        case 12: case 15: case 17: case 31: case 32: case 33: case 35: case 41: case 42:
            keys = 2;
            break;
        case 19: keys = 3; break;
        case 40: keys = 5; break;
        }
        std::string order = " DESC";
        for (int i = 1; i <= keys; ++i) order += ", " + std::to_string(i);
        replace(sql, " DESC", order);
    }
    return sql;
}

std::array<std::string, count> read_queries(duckdb_connection con, const char *path) {
    std::ifstream file(path, std::ios::binary);
    if (!file) throw std::runtime_error(std::string("cannot open ") + path);
    std::string bytes(8272, '\0');
    if (!file.read(bytes.data(), bytes.size()) || file.peek() != EOF ||
        Result(con, "SELECT (sha256(" + literal(bytes) + ") = " + literal(sql_digest) +
                    ")::INT").answer(1) != "1")
        throw std::runtime_error("ClickBench SQL checksum mismatch");
    std::array<std::string, count> queries;
    std::istringstream input(bytes);
    for (int i = 0; i < count; ++i) {
        if (!std::getline(input, queries[i])) throw std::runtime_error("missing ClickBench query");
        queries[i] = adapt(i + 1, queries[i]);
    }
    return queries;
}

void perf_toggle(char **paths, std::string_view command) {
    if (!paths) return;
    const int out = open(paths[0], O_WRONLY);
    if (out < 0) throw std::runtime_error("opening perf control failed");
    const int in = open(paths[1], O_RDONLY);
    ssize_t sent;
    do {
        sent = write(out, command.data(), command.size());
    } while (sent < 0 && errno == EINTR);
    char ack[5];
    size_t n = 0;
    while (in >= 0 && sent == static_cast<ssize_t>(command.size()) && n < sizeof(ack)) {
        const auto got = read(in, ack + n, sizeof(ack) - n);
        if (got < 0 && errno == EINTR) continue;
        if (got <= 0) break;
        n += got;
    }
    close(out);
    if (in >= 0) close(in);
    if (n != sizeof(ack) || std::string_view(ack, n) != std::string_view("ack\n\0", 5))
        throw std::runtime_error("perf acknowledgement failed");
}

void time_query(duckdb_connection con, const std::string &sql, int id, int rounds, char **paths) {
    const auto expected = Result(con, sql).answer(id);
    bool same = true;
    perf_toggle(paths, "enable\n");
    const auto start = Clock::now();
    for (int i = 0; i < rounds; ++i) same = Result(con, sql).answer(id) == expected && same;
    const auto ns = std::chrono::duration_cast<std::chrono::nanoseconds>(Clock::now() - start);
    perf_toggle(paths, "disable\n");
    if (!same) throw std::runtime_error("query answer changed");
    std::cout << "{\"queries\":" << rounds << ",\"answer\":\"" << expected
              << "\",\"kernel_ns\":" << ns.count() << "}\n";
}

} // namespace

int main(int argc, char **argv) try {
    const std::string_view mode = argc > 1 ? argv[1] : "";
    const bool timed = mode == "time";
    const bool answers = mode == "answers";
    const bool measure = !timed && !answers;
    if ((measure && argc > 7) || (answers && (argc < 3 || argc > 4)) ||
        (timed && (argc < 5 || argc > 8)))
        throw std::runtime_error("usage: peer [PATH_OR_GLOB [all|QID [THREADS [MEMORY [SPILL [QUERIES]]]]]]\n"
                                 "       peer answers PATH_OR_GLOB [QUERIES]\n"
                                 "       peer time PATH_OR_GLOB QID ROUNDS [perf.ctl perf.ack] [QUERIES]");
    const auto path = !measure ? argv[2] : argc > 1 ? argv[1] : "target/hits.parquet";
    const int id = timed ? positive(argv[3]) :
                   measure && argc > 2 && std::string_view(argv[2]) != "all" ? positive(argv[2]) : 0;
    if (id > count) throw std::runtime_error("expected query ID 1..43 or all");
    const bool supplied = measure ? argc == 7 : answers ? argc == 4 : argc == 6 || argc == 8;
    Database database;
    database.open(measure && argc > 3 ? positive(argv[3]) : 1, measure && argc > 4 ? argv[4] : "4GB",
                  measure && argc > 5 ? argv[5] : "64GB");
    const auto queries = read_queries(database.con, supplied ? argv[argc - 1] : "target/queries.sql");
    Result(database.con, "CREATE VIEW hits AS SELECT * REPLACE ("
                         "DATE '1970-01-01' + CAST(EventDate AS INTEGER) AS EventDate, "
                         "make_timestamp(EventTime * 1000000::BIGINT) AS EventTime"
                         ") FROM read_parquet(" + literal(path) +
                         ", binary_as_string=true, hive_partitioning=false)");
    for (int q = id ? id : 1; q <= (id ? id : count); ++q) {
        try {
            if (timed) {
                time_query(database.con, queries[q - 1], q, positive(argv[4]), argc >= 7 ? argv + 5 : nullptr);
            } else {
                const auto start = Clock::now();
                std::string answer = Result(database.con, queries[q - 1]).answer(q);
                const auto ns = std::chrono::duration_cast<std::chrono::nanoseconds>(Clock::now() - start);
                std::cout << q << ' ';
                if (measure) std::cout << ns.count() << ' ';
                std::cout << answer << '\n' << std::flush;
            }
            if (!std::cout) throw std::runtime_error("could not write result");
        } catch (const std::exception &error) {
            throw std::runtime_error("Q" + std::to_string(q) + " " + error.what());
        }
    }
    return 0;
} catch (const std::exception &error) {
    std::cerr << "peer: " << error.what() << '\n';
    return 1;
}
