# Streaming HTTP/1.1 reverse proxy

Install nginx and the libevent, OpenSSL and libcurl development packages. Run `make check` or `make bench` as in the [shared method](../resp-kv/METHOD.md). This run used nginx 1.28.3, libevent 2.1.12, OpenSSL 3.5.5 and libcurl 8.18.0. The proxies take turns on port 32754. The common libevent origin listens on 32757.

The [Hirsel proxy](main.hirsel) relays GET targets through `std.http_client`, forwards end-to-end response fields and hands the body to `std.http.response_pooled`. The [nginx peer](nginx.conf) runs in one process with proxy buffering off. Each retains up to 64 idle upstream connections.

The [driver](load.c) requests deterministic binary bodies in 16 KiB HTTP chunks. Before each row the origin withholds the second chunk of a probe until the client acknowledges receiving body data through a separate pipe. This catches full-response buffering. Each of 64 concurrent clients then warms a persistent connection. Every transfer must have status 200, chunked framing, the right byte count and the expected SHA-256. A fresh downstream dial after warmup fails the row. The origin echoes its peer port so the driver also requires at most 64 distinct upstream sockets across the warm and measured requests.

Each client measures 64, 8 or 4 requests depending on size. Latency runs through the final HTTP transfer including incremental hashing. Digest comparison is inside the throughput window. MiB/s counts body bytes only.

| Body | Server | Req/s | MiB/s | p50 ms | p99 ms | Peak KiB |
|---|---|---:|---:|---:|---:|---:|
| 64 KiB | Hirsel | 8531 / 8393 | 533 / 525 | 7.12 / 7.12 | 17.42 / 23.42 | 14652 / 14724 |
| 64 KiB | nginx | 8037 / 6745 | 502 / 422 | 8.21 / 8.88 | 10.90 / 15.54 | 10244 / 10184 |
| 1 MiB | Hirsel | 930 / 760 | 930 / 760 | 66.12 / 82.60 | 113.53 / 132.92 | 13864 / 14236 |
| 1 MiB | nginx | 660 / 526 | 660 / 526 | 75.55 / 112.49 | 210.98 / 205.92 | 10216 / 10240 |
| 4 MiB | Hirsel | 213.8 / 213.9 | 855 / 856 | 198.13 / 254.32 | 700.80 / 645.08 | 14260 / 13960 |
| 4 MiB | nginx | 195.2 / 145.2 | 781 / 581 | 230.40 / 369.53 | 869.36 / 876.56 | 10436 / 10176 |

[Receipts](results.txt) include warm responses in the verification counts. Hirsel used more RSS and had a higher 64 KiB p99. Its [CPU profile](profile.txt) attributes 5.19% of sampled user time to live paired sends, 2.81% to host socket sends and 2.67% to host sendmsg.

Two implementation details affected the comparison.

* Opening reusable upstream connections inside the handler led to HTTP 503 under sustained load. The runtime reported 216,081 bytes available for a 262,144-byte handler reservation. Opening and retaining the boxed connections in the pool task resolved the failure with the same handler limit.
* With default upstream socket settings, both proxies took 42–43 ms at the median for 64 KiB and used under 18% CPU. [That diagnostic run](before-nodelay.txt) used the same driver without the origin's TCP_NODELAY setting. Turning it on brought both medians below 9 ms. Host load also varied, so the two runs do not isolate an exact speedup.
