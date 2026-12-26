# Positional full-text search

Run `make measure CPU=25` on Linux with Hirsel, Make, taskset, a C++17 compiler and
SQLite development files with FTS5 enabled. Hirsel fetches the locked
[search package](https://github.com/hirsel-lang/search/tree/94aa6c65890f4cc962ad638394b5a04bb8b276bd/search)
and bitpack on first use. Both engines consume the same generated 2,597,335-byte
corpus of 8,192 synthetic geographic articles, one article per line. Terms vary in
frequency, relative position and document length. Some articles contain both phrase
words in the wrong order or with intervening words.

[Hirsel](main.hirsel) builds a positional index on an in-memory Store table. It commits
128 articles per batch and runs the projector until idle. [SQLite](peer.cpp) creates
an in-memory FTS5 table and inserts all articles in one prepared transaction. Build
time includes opening the database, schema, indexing and commits, with file reading
and fixture creation outside both timers. This measures each engine's complete build
path with those transaction choices.

Each process warms all six prompts once and then cycles through them 50 times.
Each timed search includes a fresh read or SQL statement, ranking and collection of
ten results. Filtered searches restrict eligibility to article IDs congruent to 1
modulo 4 while keeping whole-corpus statistics. Ties use ascending article ID.

## Score comparison

Both engines use their native BM25 with k1 = 1.2 and b = 0.75. FTS5 returns a negative
score and uses log(r) for IDF, where r = (N − df + 0.5)/(df + 0.5). Hirsel uses
log(1 + r). The peer checks r > 1, reads df from fts5vocab and multiplies the negated
FTS5 score by log(1 + r)/log(r) inside the timer. This factor preserves order.

Hirsel scores individual terms and requires adjacent positions for a phrase. FTS5
therefore ranks the individual terms and applies a separate quoted MATCH for membership.
The generator gives the two terms in each phrase equal document frequencies, verified
at query time, so one scale factor covers both. Their within-document frequencies
can differ. This is a comparison of matched scoring semantics. An unmodified quoted
FTS5 query scores an entire phrase as one unit.

Every pair compares all 3,000 ranked IDs and normalized scores rounded to eight
decimal places. Raw floating-point scores are not bit-identical. [Top tens](results/top10.txt)
give IDs and integer scores in units of 10⁻⁸. [SHA-256](results/files.sha256) covers the corpus
and both complete timing-free logs.

## Measurements

Three interleaved pairs on logical CPU 25 of a shared Intel Core i9-13900, Linux x86-64.
Hirsel `e53f109959` release, SQLite 3.46.1 and GCC 15.2 `-O3`.
Build rate is the median across builds. Latencies are nearest-rank percentiles across
300 measured searches per class per engine. [Samples](results/times.tsv) use nanoseconds.

| Work | Hirsel | SQLite FTS5 |
|---|---:|---:|
| Index, docs/s | 5,799 | 241,170 |
| BM25, p50 / p99 ms (0 glacier, 3 lake) | 0.234 / 0.305 | 0.538 / 0.954 |
| Phrase, p50 / p99 ms (1 stone bridge, 4 alpine lake) | 1.243 / 1.320 | 1.031 / 1.309 |
| Filtered, p50 / p99 ms (2 alpine, 5 bridge) | 0.530 / 0.581 | 0.390 / 0.421 |

Indexing is the largest gap. A separate release profile of the full Hirsel run
ranked small allocations, slot returns, list growth, frees and the search package's
`pack_tail_from_parts` among the top self-cycle costs. Those samples include queries.
On SQLite, applying the phrase membership test to `+rowid` avoided repeated rowid
lookups on this host. The same ranked results took about 1 ms instead of 76 ms.
