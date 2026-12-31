# Hirsel benchmarks

Benchmarks written in [Hirsel](https://github.com/hirsel-lang/hirsel). Each suite has its own
directory with pinned dependencies and the commands to reproduce it.

| Suite | Measures |
|---|---|
| [alloc-stress](alloc-stress/) | Multi-threaded allocator throughput and RSS (`xmalloc`, `alloc-test`, `larson`, `cache-scratch`) beside C and Rust |
| [archive-compress](archive-compress/) | `tar`, `zstd`, and `gzip` archive/compression throughput and parity beside GNU `tar`, `zstd`, and `gzip` |
| [branch-search](branch-search/) | Chess `perft` and CDCL SAT solving beside C and MiniSat, with canonical perft and SAT conformance tests |
| [clickbench](clickbench/) | All 43 ClickBench queries in native Hirsel over Parquet, with exact DuckDB checks |
| [CLI comparison](cli-suite/) | 18 tools on one CPU, with SHA-256 verification and a combined Markdown report |
| [dns](dns/) | Authoritative UDP/TCP DNS QPS and wire-exact conformance beside C `ldns` |
| [fts-search](fts-search/) | Full-text indexing and BM25 Top-10 search latency beside SQLite FTS5 |
| [gapbs](gapbs/) | Five GAPBS graph kernels (BFS, SSSP, PageRank, Connected Components, Triangle Counting) beside C++ GAPBS |
| [git-ops](git-ops/) | Real `git` vs `hirsel-git` `status`, `diff`, `log`, and packed `rev-list` parity and timing |
| [grep](grep/) | 28 search timings and two pattern checks for hgrep, bgrep and ripgrep |
| [http](http/) | Plaintext and JSON over HTTP/1.1 beside Go and H2O, with TechEmpower's tests |
| [image-codec](image-codec/) | QOI encode/decode, PNG encode/decode, and bilinear resize beside C (`stb_image`/`qoi.h`) |
| [jq](jq/) | 38 JSON filters and upstream CLI conformance for hjq, jq, kjq and bjq, plus optional jaq timings |
| [lang-bench](lang-bench/) | `terraphim/lang-bench` substrate suite (Aho-Corasick, aHash 0.8.12, FxHash, ordered B+ tree) beside Rust with bit-for-bit sink parity |
| [primes-drag-race](primes-drag-race/) | Faithful odd-only Sieve of Eratosthenes (`bits=1` and `bits=8`) beside C17, C++20, and Rust |
| [language-index](language-index/) | 96 small programs beside C, from the Agentic Language Index |
| [llama2](llama2/) | FP32 and Q8_0 Transformer inference (`stories15M`) beside `llama2.c` |
| [orderbook](orderbook/) | L3 limit order book matching throughput, tail latency (p50–p99.99), and RSS beside C++ |
| [osprey-compute-kernels](osprey-compute-kernels/) | 22 pinned Osprey compute kernels with faithful Hirsel and C peers, exact output and work checks |
| [kujo-kernels](kujo-kernels/) | Kujo Grace–Ichor numeric, JSON, fractal and sort shapes with faithful, jump and hoisted controls |
| [json-koru](json-koru/) | Koru-shaped JSON recognition, token, DOM and typed extraction lanes beside Go `encoding/json` |
| [iteration-koru](iteration-koru/) | Koru iteration, bounded-channel and task fan-in shapes beside Rust with FIFO and liveness checks |
| [ecs-koru](ecs-koru/) | Koru-shaped dense/sparse ECS, layout, churn and fusion kernels with derived C checksums |
| [osprey-compute-kernels](osprey-compute-kernels/) | 22 pinned Osprey compute kernels with faithful Hirsel and C peers, exact output and work checks |
| [kujo-kernels](kujo-kernels/) | Kujo Grace–Ichor numeric, JSON, fractal and sort shapes with faithful, jump and hoisted controls |
| [json-koru](json-koru/) | Koru-shaped JSON recognition, token, DOM and typed extraction lanes beside Go `encoding/json` |
| [iteration-koru](iteration-koru/) | Koru iteration, bounded-channel and task fan-in shapes beside Rust with FIFO and liveness checks |
| [ecs-koru](ecs-koru/) | Koru-shaped dense/sparse ECS, layout, churn and fusion kernels with derived C checksums |
| [pkg-registry](pkg-registry/) | Package lock/verify/pack beside Cargo, plus live loopback `registry` HTTPS/HTTP throughput, latency, RSS, and security laws |
| [proc-dag](proc-dag/) | Serial and parallel subprocess DAG execution and syscall counts beside C and Rust |
| [proxy-stream](proxy-stream/) | Streaming HTTP L7 reverse proxy throughput and SHA-256 parity beside nginx |
| [radix-retriever](radix-retriever/) | One-million-pixel LSD radix restore of `dog.gray`, ported from Kujo |
| [resp-kv](resp-kv/) | Pipelined RESP2/RESP3 key-value throughput (`P=1` and `P=16`) beside Redis |
| [simdjson](simdjson/) | JSON parsing, traversal, and serialization across 6 corpora (`canada.json`, etc.) beside `simdjson` |
| [Store analytics](store-analytics/) | Durable Store.Log publication, compaction, restart and DataFrame queries with DuckDB readback |
| [twelve-dollar-server](twelve-dollar-server/) | A JSON API over SQLite on one virtual CPU, from the $12 server challenge |
| [UI](ui/) | Draw lists alongside Rune, offscreen Vulkan submissions alongside GPUI, and chat interactions |
| [ws-fanout](ws-fanout/) | High-connection WebSocket pub/sub fan-out memory per connection and delivery parity beside `libwebsockets` |

Run `make -C cli-suite measure` to compare Hirsel, the available b-series
tools and the fastest verified original per case. The [suite guide](cli-suite/)
lists dependencies and explains how to select a CPU or use local builds.

[wc](wc/) · [sort](sort/) · [fd](fd/) · [sd](sd/) · [du](du/) · [awk](awk/) · [csv](csv/) · [loc](loc/) · [bat](bat/) · [hash](hash/) · [grep](grep/) · [sed](sed/) · [fzf](fzf/) · [jq](jq/) · [diff](diff/) · [toml](toml/) · [md](md/) · [ps](ps/)

Licensed under [MIT](LICENSE).

## Additional suites

| Suite | Measures |
|---|---|
| [actor-churn](actor-churn/) | Actor lifecycle, placement, recovery, and durability under load |
| [agent-durability](agent-durability/) | Agent turn durability, storage, and compaction behavior |
| [bench](bench/) | Compile, edit-loop, cross-build, multicore, and workload suites |
| [cold-deploy](cold-deploy/) | Cold deployment qualification and receipt validation |
| [compiler-generations](compiler-generations/) | Compiler generation and emitted-program timing |
| [data-structures](data-structures/) | Data-structure workloads with peer implementations |
| [kyber](kyber/) | Delivery, joins, contention, saturation, and bandwidth |
| [langarena](langarena/) | Language benchmark corpus and execution harnesses |
| [parquet-bench](parquet-bench/) | Parquet reads, projections, predicates, and writes with parity checks |
| [per-token](per-token/) | Per-token throughput and accounting workloads |
| [schema](schema/) | Result, receipt, and release-manifest schemas |
| [sharkbench](sharkbench/) | Application benchmark harnesses and comparison evidence |
| [speedtest](speedtest/) | Benchmarks Game workloads and peer implementations |
| [stackbench](stackbench/) | Application-stack benchmark and qualification harness |
| [store-bench](store-bench/) | Embedded-store throughput, durability, and final-state checksums |
| [tools](tools/) | Benchmark judges, validators, fixtures, and build helpers |
| [twins](twins/) | Paired benchmark workloads and comparison harnesses |

Each suite documents its dependencies and reproduction commands. Concise result summaries are kept with the relevant suite, while transient logs, raw traces, local toolchains, and build products stay out of version control.
