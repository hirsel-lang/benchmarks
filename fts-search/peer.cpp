#include <sqlite3.h>
#include <chrono>
#include <cmath>
#include <fstream>
#include <iostream>
#include <stdexcept>
#include <vector>

using Clock = std::chrono::steady_clock;
using namespace std::chrono;
sqlite3 *db;

void check(int rc, int expected = SQLITE_OK) {
    if (rc != expected) throw std::runtime_error(sqlite3_errmsg(db));
}

void exec(const char *sql) {
    check(sqlite3_exec(db, sql, nullptr, nullptr, nullptr));
}

struct Statement {
    sqlite3_stmt *p;
    explicit Statement(const std::string &sql) {
        check(sqlite3_prepare_v2(db, sql.c_str(), -1, &p, nullptr));
    }
    ~Statement() { sqlite3_finalize(p); }
};

int df(const std::string &term) {
    Statement query("SELECT doc FROM vocab WHERE term=?");
    check(sqlite3_bind_text(query.p, 1, term.c_str(), -1, SQLITE_STATIC));
    check(sqlite3_step(query.p), SQLITE_ROW);
    return sqlite3_column_int(query.p, 0);
}

int main() {
    std::ifstream input("target/articles.txt");
    std::vector<std::string> docs;
    for (std::string line; std::getline(input, line);) docs.push_back(line);
    if (docs.empty()) return 1;
    auto start = Clock::now();
    check(sqlite3_open(":memory:", &db));
    exec("CREATE VIRTUAL TABLE pages USING fts5(body);"
         "CREATE VIRTUAL TABLE vocab USING fts5vocab(pages, row); BEGIN");
    {
        Statement insert("INSERT INTO pages(body) VALUES(?)");
        for (auto &doc : docs) {
            check(sqlite3_bind_text(insert.p, 1, doc.data(), doc.size(), SQLITE_STATIC));
            check(sqlite3_step(insert.p), SQLITE_DONE);
            check(sqlite3_reset(insert.p));
        }
    }
    exec("COMMIT");
    auto elapsed = duration_cast<nanoseconds>(Clock::now()-start).count();
    std::cout << "build " << docs.size() << " " << elapsed << '\n';
    const std::string prompts[] = {"glacier","stone bridge","alpine","lake","alpine lake","bridge"};
    for (int i=0; i<306; ++i) {
        auto &q = prompts[i%6];
        start = Clock::now();
        auto split = q.find(' ');
        auto first = q.substr(0, split);
        int n = df(first);
        double odds = (docs.size()-n+0.5)/(n+0.5);
        if (odds <= 1) throw std::runtime_error("IDF floor");
        double scale = std::log1p(odds)/std::log(odds);
        std::string sql = "SELECT rowid, -bm25(pages) AS score FROM pages WHERE pages MATCH ?";
        if (i%3==1) {
            if (df(q.substr(split+1)) != n) throw std::runtime_error("unequal phrase term DF");
            sql += " AND +rowid IN (SELECT rowid FROM pages WHERE pages MATCH ?)";
        }
        if (i%3==2) sql += " AND rowid%4=1";
        std::vector<std::pair<int,double>> hits;
        {
            Statement query(sql+" ORDER BY score DESC, rowid LIMIT 10");
            check(sqlite3_bind_text(query.p, 1, q.c_str(), -1, SQLITE_STATIC));
            if (i%3==1) {
                auto phrase = '"' + q + '"';
                check(sqlite3_bind_text(query.p, 2, phrase.c_str(), -1, SQLITE_TRANSIENT));
            }
            int rc;
            while ((rc=sqlite3_step(query.p))==SQLITE_ROW)
                hits.emplace_back(sqlite3_column_int(query.p,0),sqlite3_column_double(query.p,1)*scale);
            check(rc, SQLITE_DONE);
        }
        elapsed = duration_cast<nanoseconds>(Clock::now()-start).count();
        if (hits.size()!=10) return 1;
        if (i>=6) {
            std::cout << "query " << i%6 << ' ' << elapsed;
            for (auto [key,score] : hits) std::cout << ' ' << key << ':' << std::llround(score*1e8);
            std::cout << '\n';
        }
    }
    check(sqlite3_close(db));
}
