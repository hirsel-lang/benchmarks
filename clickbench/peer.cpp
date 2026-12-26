#include <duckdb.h>
#include <chrono>
#include <iostream>
#include <stdexcept>
#include <string>

using Clock = std::chrono::steady_clock;

struct Query { int id; const char *sql; };

const Query queries[] = {
    {1, "SELECT COUNT(*) FROM hits"},
    {2, "SELECT COUNT(*) FROM hits WHERE AdvEngineID <> 0"},
    {3, "SELECT SUM(AdvEngineID), COUNT(*), SUM(ResolutionWidth) FROM hits"},
    {5, "SELECT COUNT(DISTINCT UserID) FROM hits"},
    {6, "SELECT COUNT(DISTINCT SearchPhrase) FROM hits"},
    {8, "SELECT AdvEngineID, COUNT(*) AS c FROM hits WHERE AdvEngineID <> 0 GROUP BY AdvEngineID ORDER BY c DESC, AdvEngineID"},
    {13, "SELECT hex(SearchPhrase), COUNT(*) AS c FROM hits WHERE SearchPhrase <> '' GROUP BY SearchPhrase ORDER BY c DESC, SearchPhrase LIMIT 10"},
    {16, "SELECT UserID, COUNT(*) AS c FROM hits GROUP BY UserID ORDER BY c DESC, UserID LIMIT 10"},
    {20, "SELECT UserID FROM hits WHERE UserID = 435090932899640449"},
    {21, "SELECT COUNT(*) FROM hits WHERE URL LIKE '%google%'"},
};

int main() {
    duckdb_database db;
    duckdb_connection con;
    duckdb_config config;
    if (duckdb_create_config(&config) || duckdb_set_config(config,"threads","1") ||
        duckdb_open_ext(nullptr,&db,config,nullptr) || duckdb_connect(db,&con)) return 1;
    duckdb_destroy_config(&config);
    if (duckdb_query(con,"CREATE VIEW hits AS SELECT * FROM read_parquet('target/hits.parquet', binary_as_string=true)",nullptr))
        throw std::runtime_error("opening hits.parquet");
    for (auto [id,sql] : queries) {
        auto start = Clock::now();
        duckdb_result result;
        if (duckdb_query(con,sql,&result)) throw std::runtime_error(duckdb_result_error(&result));
        std::string answer;
        for (idx_t row=0; row<duckdb_row_count(&result); ++row) {
            for (idx_t col=0; col<duckdb_column_count(&result); ++col) {
                char *value = duckdb_value_varchar(&result,col,row);
                if (!value) throw std::runtime_error("null");
                if (col) answer += '|';
                answer += value;
                duckdb_free(value);
            }
            if (id==8 || id==13 || id==16 || id==20) answer += '|';
        }
        duckdb_destroy_result(&result);
        auto ns = std::chrono::duration_cast<std::chrono::nanoseconds>(Clock::now()-start).count();
        std::cout << id << ' ' << ns << ' ' << answer << '\n';
    }
    duckdb_disconnect(&con);
    duckdb_close(&db);
}
