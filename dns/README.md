# Authoritative DNS on UDP and TCP

Install ldns development headers and library. Run `make check` or `make bench` following the [shared method](../resp-kv/METHOD.md). The [Hirsel server](main.hirsel) uses [hirsel-lang/dns](https://github.com/hirsel-lang/dns/tree/2b26bd8e3e925f7b7e55bad03c6eb79b182f82b9) for name matching, wire decoding and compressed encoding. The [C peer](peer.c) uses ldns 1.8.4. Both listen on port 32753 over both transports.

The zone answers IN queries for bench.test with 192.0.2.1, 2001:db8::1 and the TXT string `benchmark`, all with TTL 60. The negative fixture queries absent.test and expects NXDOMAIN with an empty authority section. This workload excludes recursion, EDNS, negative caching and transfers.

The [driver](load.c) builds queries with ldns. Four fixed reply vectors independently specify every byte including flags, counts, compression pointers and TTLs. One persistent TCP stream checks all four length-prefixed answers before UDP load. TCP serves one connected client at a time. Sixteen connected UDP sockets each send 8,192 queries with varying IDs, one outstanding per socket. Both transports reject a wrong size or byte. No retries.

| Server | QPS | p50 µs | p99 µs |
|---|---:|---:|---:|
| Hirsel | 283266 / 298953 | 51.76 / 49.10 | 89.64 / 116.63 |
| C with ldns | 247276 / 315852 | 63.76 / 50.54 | 116.03 / 55.72 |

[Receipts](results.txt) cover 131,072 UDP responses per timed row. Both implementations used nearly a full CPU and the throughput order reversed. Hirsel reuses datagram buffers and batches sends and receives, while the C loop handles a datagram per poll. That difference limits how much the result can say about the DNS codecs in isolation.

In the [CPU profile](profile.txt), small allocation and free together account for 15.81% of sampled Hirsel user CPU. UDP refill and window handling add 6.32%. The peer also spends 8.95% in malloc and 8.02% in cfree. Reusable decode and encode storage is a candidate for investigation.
