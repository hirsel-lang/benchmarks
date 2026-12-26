# WebSocket broadcast to 10,000 subscribers

Install libwebsockets and libcurl development packages with WebSocket support. Run `make check` or `make bench` as in the [shared method](../resp-kv/METHOD.md). The recorded builds use libwebsockets 4.3.5 and libcurl 8.18.0. The driver raises the soft descriptor limit to the smaller of 65,536 and the hard limit. It reserves 32 descriptors and budgets three per curl session, including the publisher.

The [Hirsel hub](main.hirsel) uses the kit's `std.websocket` upgrade, masked input decoder and server encoder. It keeps split sockets in a list and encodes each broadcast once. The [C hub](peer.c) uses libwebsockets writable callbacks. The [driver](load.c) upgrades subscribers sequentially on port 32755 at /hirsel with the hirsel.17 subprotocol, checks the 101 response and selected protocol, then opens one publisher. Ramp rate includes client handshake work. The cohort stays fixed. Subscribers only receive, and one slow receiver can hold up the next broadcast. There is no churn or concurrent publication.

An epoll loop checks every 128-byte binary message by subscriber and sequence, including payload, length, duplicate delivery and final unexpected readiness. A new broadcast starts once all subscribers have received the previous one. Latency spans the publisher's send through client verification of each delivery. One warm broadcast is reported separately. Process KiB per connection divides total live RSS by 10,001, with the publisher included.

| Server | Upgrades/s | p50 ms | p99 ms | KiB/connection |
|---|---:|---:|---:|---:|
| Hirsel | 16077 / 8459 | 35.53 / 39.91 | 77.95 / 98.82 | 0.414 / 0.419 |
| C with libwebsockets | 581 / 593 | 47.49 / 52.39 | 109.72 / 110.34 | 6.265 / 6.266 |

[Receipts](results.txt) cover 200,000 verified deliveries per timed row plus 10,000 warm deliveries. First-wave p99 reached 231–234 ms for Hirsel and 243–288 ms for the peer. Both servers used over 93% of their CPU during steady delivery. The fixed cohort lets Hirsel omit per-reader tasks. The peer maintains a general event loop for all sockets.

The [CPU profile](profile.txt) puts 26.26% of Hirsel user samples in host socket send and live paired send combined, with another 11.62% in socket_row and socket_at. The C peer spends 81.35% in lws_dll2_add_sorted across the full workload. The ramp gap is specific to these implementations and this connection pattern.
