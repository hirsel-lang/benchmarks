# Method

## What runs

| Server | Source | Settings that matter |
|---|---|---|
| Hirsel `std.http` | [server/main.hirsel](server/main.hirsel) | One worker, the library's defaults: 512 connections, idle ones closed after 60 s |
| Axum on Hyper | TechEmpower's `axum` entry, unchanged, from its own lock file | One CPU, so one Tokio thread; `lto = "fat"`, one codegen unit, `-C target-cpu=native`, mimalloc |
| Go `net/http` | TechEmpower's `go-std` entry, unchanged | One CPU, so `GOMAXPROCS` is 1; `GOAMD64=v3` as in its Dockerfile |
| H2O | TechEmpower's `h2o` entry, unchanged | `-t1`, `-O3 -march=native` as in its Dockerfile, no database |

The Axum entry's lock file and Dockerfile fix Axum 0.8.7, Hyper 1.8.1, hyper-util 0.1.18, Tokio 1.48.0
and Rust 1.91. It serves HTTP/1 through Hyper with Nagle's algorithm off and flushes pipelined replies
together. It always listens on port 8000. CI does not build it: `check --no-axum` leaves it out.

The programs are built for different CPUs and take memory from different allocators. All of it is what
the entry, or the pinned Hirsel compiler, does by itself:

| Server | CPU target | Allocator |
|---|---|---|
| Hirsel | x86-64-v2; code with vectors also has a v3 version, chosen when the program starts | the one in Hirsel's runtime |
| Axum | the machine that builds it (`native`) | mimalloc |
| Go | x86-64-v3 | the one in Go's runtime |
| H2O | the machine that builds it (`native`) | glibc, with H2O's own pools |

[Other servers](#with-tls) answer over TLS.

The four servers pass the same checks but do not send the same bytes:

| Server | Besides status, type, length, server and date | `Content-Type` of `/plaintext` | Reply head, plaintext / JSON |
|---|---|---|---:|
| Hirsel | nothing | `text/plain` | 118 / 124 bytes |
| Go | a newline after the JSON object | `text/plain` | 114 / 120 bytes |
| H2O | `Connection: keep-alive` | `text/plain` | 139 / 145 bytes |
| Axum | nothing | `text/plain; charset=utf-8` | 131 / 122 bytes |

## Defaults and matched limits

There are two comparisons, never mixed in one table. In the first every server has its defaults. In the
second (`measure --matched`) Hirsel's server takes 4,096 connections and keeps idle ones for a day,
because the programs of Go and Axum have no limit on either. The peers run the same in both. CPUs,
memory and load are always the same.

[pins.json](pins.json) fixes the compiler, the TechEmpower commit, wrk2, h2load and its libraries, the
Python packages of the validators and the digest of each base image. The Dockerfiles also install Ubuntu
packages, which are whatever Ubuntu serves on the day of the build. The receipt records the image IDs.

TechEmpower archived its project in March 2026. The pin is its last commit.

Every server runs in a container with one CPU, 2 GiB of memory, the host's network and the
privileges and file limit TechEmpower gives its containers. The generator has other physical cores.
Everything uses the loopback interface of one machine.

## Requests

`/plaintext` is requested with 16 requests per batch on each connection, `/json` one at a time, with
TechEmpower's request headers. Both use 256 connections, TechEmpower's lowest plaintext level and its
second highest JSON level. `/json` encodes an object for every request. On HTTP/1.1, Hirsel's
`/plaintext` and `/vary/{n}` handlers pass the static literal body through `std.http.response_frozen`
(matching Axum's static string) while keeping dynamic headers and JSON encoding unchanged.

Two workloads are ours: `plaintext single`, without pipelining, and `json new connections`, where each
request opens its own connection.

The `echo` suite is a focused adaptation of [`jamesward/http_benchmarks`](https://github.com/jamesward/http_benchmarks),
pinned to commit `7b8d97f7b619bd6a5d20849fc0b032d07b71f99a` under Apache-2.0. It sends one request at a
time over plain HTTP/1.1 to `POST /ping`, with a JSON body containing `message`. The response must echo
that message and include `status: "ok"`. It has separate 100-connection and 400-connection rows so
connection scaling is visible without duplicating the existing static GET rows. Hirsel and Go use the
same route and body cap of 1 KiB. The Go peer is built from this repository's `go-tls/main.go` as the
`go-post` image. We do not execute any upstream benchmark server.

The load differs from TechEmpower's. Theirs sends the next request when the last one is answered;
this one sends on a schedule. So no number here compares with a TechEmpower result.

## With TLS

TechEmpower has no test with TLS, HTTP/2 or HTTP/3, so everything in this section is an adaptation of
its two tests. The replies are the same and are checked the same way.

| Server | HTTP/1.1 and HTTP/2 | HTTP/3 |
|---|---|---|
| Hirsel, [tls-server/main.hirsel](tls-server/main.hirsel) | `std.http` and `h2` | `h3` on `quic` |
| Go, [go-tls/main.go](go-tls/main.go) | `net/http` | none in its standard library |
| H2O | TechEmpower's `h2o` entry with a certificate | H2O's own server from the same build, [h2o-http3/h2o.conf](h2o-http3/h2o.conf) |

TechEmpower's H2O program has no HTTP/3. H2O's own server does, but it sends both replies from files:
it encodes no JSON object, which the other servers do for every request, and it reaches the JSON file
through a redirect inside the server.

Every server presents the same certificate, ECDSA with P-256, made by `prepare`.

| Workload | Connections | Requests under way per connection |
|---|---:|---:|
| `h1 plaintext` | 256 | 16, pipelined |
| `h2` and `h3 plaintext streams` | 6 | 100, each on its own stream |
| `h1`, `h2` and `h3 json` | 256 | 1 |
| `json full`: each request on a new connection, with a full handshake | up to 256 | 1 |
| `json resumed`: each request on a new connection that resumes a session | up to 256 | 1 |

The latency of a request on a new connection includes the handshake, and that of a late one the wait
for a free place among the 256. No request is sent as early data.

Every connection has to be exactly this, or the run does not count:

- the protocol asked for, agreed by ALPN; for HTTP/1.1 the server may also stay silent, as H2O does, since
  that is what TLS carries when nothing was agreed
- TLS 1.3 with `TLS_AES_128_GCM_SHA256` and X25519
- the pinned certificate, and a valid signature with its key
- resumed in the `resumed` workloads, and not resumed in the others

Over TCP the generator offers nothing else, so a server that wants something else fails the handshake.
Over QUIC it compares what the handshake agreed on.

A server that gives the generator no session has no `resumed` result. That is Hirsel over HTTP/1.1
and HTTP/2, which has no session tickets there.

[h2load](https://nghttp2.org/documentation/h2load.1.html), built from pinned sources on OpenSSL,
repeats the loads at the common rate, except the resumed ones. It has to report the same protocol, TLS
version, cipher and key exchange.

## One changing header

`--suite vary` asks for eight routes, `/vary/0` to `/vary/7`. Each answers `Hello, World!` with one more
header, `X-Variant`, whose value has 4, 11, 19, 26, 34, 41, 52 or 60 bytes. The routes and values are
those of [cleverNet's comparison](https://github.com/cleverlang/clevernet/tree/bda8c2930b57f1a42e8fdaf62607e6efc0c6f977/bench/rivals)
(Apache-2.0 WITH LLVM-exception). A server that keeps the last encoded head, or a compressed one, gains
less when every reply on a connection differs from the one before.

| Workload | Connections | Streams per connection |
|---|---:|---:|
| `vary` and `h1 vary` | 32 | one request at a time |
| `h2 vary` and `h3 vary` | 16 | 1 |
| `h2 vary streams` and `h3 vary streams` | 16 | 32 |

Each exists twice. `rotating` asks for the eight routes in turn on every connection, and the connections
begin at different ones. `fixed` always asks for `/vary/4`, whose 34 bytes are the length nearest to the
mean of the eight, 31.

A reply has to have exactly one `X-Variant` with the whole value that belongs to its request: by the
order of requests on HTTP/1.1, and by the stream on HTTP/2 and HTTP/3. A later reply is accepted by
comparison only with an earlier right reply to the same route.

There are two kinds of result, never mixed. The scheduled runs are the same as for the other workloads.
In the `closed loop` runs every connection, or every stream, sends its next request as soon as the last
one is answered, for 5 s after 1 s of warm-up. Such a run gives a throughput and has no latency
objective, since a slow server also gets fewer requests. One wrong or missing reply fails it, and the
limit on the generator's CPU time rejects it, because the generator would be what was measured.

What is not the same for all servers here:

| | Hirsel | Go | H2O |
|---|---|---|---|
| Program | the same as for the other workloads | [go-tls/main.go](go-tls/main.go), also without TLS | its own server, [h2o-http3/vary.conf](h2o-http3/vary.conf) |
| The reply | made for each request | made for each request | a file and a header from its settings, through a redirect inside the server |
| Connections | at most 512 | no limit | 1,024, its default |
| Streams per connection | HTTP/2: what 8 MiB pays for, about 120; HTTP/3: 100 | HTTP/2: 250, its default | 100, its default |

Axum is missing: TechEmpower's program has no such route, and it is used unchanged. The receipt lists
every missing server with the reason. The certificate is the one of the other workloads, ECDSA with
P-256, where cleverNet's own comparison uses Ed25519. That one also ran on another machine, so its
numbers do not compare with these.

## The generator

[tool/load.hirsel](tool/load.hirsel) is one program for all servers. Each batch is due at a fixed
time. The default `fifo` policy keeps batches in order on each connection. A connection waiting for
replies may send its next batch late. Latency and the 2 s timeout both start at the original due time.
All scored runs use this policy.

To see how a backlog in the generator affects overload, repeat a standalone open-loop load with
`--late-policy skip-50` after the optional server PID. For example, with a plaintext server on port 28480,

```
target/http-bench load 28480 plaintext plain kept 256 1 1 200000 6000 5000 6 --late-policy fifo
target/http-bench load 28480 plaintext plain kept 256 1 1 200000 6000 5000 6 --late-policy skip-50
```

At dispatch, `skip-50` skips a whole batch if it is already at least 50 ms overdue. It checks again
after opening a connection. Issued requests still have the same 100 ms objective and 2 s timeout.
The next batch keeps its original due time. HTTP/2 and HTTP/3 use a pipeline of one. The report names
the policy in `late_policy`. Rate zero still selects a closed loop and cannot use `skip-50`.

Compare the diagnostic with FIFO at the same offered rate. It can deliver more replies on time by
sending fewer requests. Skips stay in the scheduled totals for their original warm-up or measurement
window, earn no goodput and rank behind every valid reply. A percentile that falls there is null.

Every scheduled request ends in exactly one class:

- correct within 100 ms of its due time; only these count as goodput
- correct but later
- wrong
- refused: status 429 or 503
- closed: sent, but the server ended the connection without a reply
- given up: sent, but 2 s passed without a reply
- unsent because the connection or write failed, or the timeout passed before dispatch
- skipped by the generator before dispatch (`warm.skipped` or `measured.skipped`)

Every reply is checked: version, status, `Server`, `Date`, `Content-Type`, `Content-Length` and each
byte of the body. The first reply on a connection is parsed in full. A later one with the same bytes
outside the date is accepted by comparison, and any other is parsed again. `Date` must be within 3 s
of the clock.

## Objective

Set before the first measurement: 99% of requests answered within 10 ms of their due time, 99.9%
answered correctly within 100 ms, and no wrong reply.

## Highest rate

For each server and test, the search raises the rate by a quarter until a 1 s run misses the
objective, then halves the gap until it is at most 3%. The highest rate that passed then has to pass
for 5 s. If it does not, the rate drops by 3% and tries again, and from the eighth time on by 15%.
The result is 0 only when even the least rate fails: 1,000 requests/s, or 50 new connections/s. The
reported number is the goodput of that 5 s run. Within a workload the servers follow each other
directly, so a slow spell of the machine meets them all. Each search starts a new server process,
and each round starts with another server. Peak memory is that of the process after one search,
overload included.

The search starts at the last rate that passed. A first round, round 0, warms up the machine and finds
that first rate. The receipt has it, but no result uses it.

## Common rate

All servers then get the same rate: half of the slowest server's median. Latency, CPU time and
instructions come from these 10 s runs. `perf stat` counts the server's instructions from before the
first request until after the last, warm-up included.

## Overload

Every server also gets more than it can answer: 1.5 and 2 times its own median, and then all get the
same rate, twice the slowest server's median. The load lasts 6 s before 5 s are measured, because the
first clients give up after 2 s and a server's lasting rate shows only after that. Each run starts a new
server process.

With 256 connections most of the backlog waits in the generator, so even a server that keeps its full
speed answers late. With 4,096 connections nearly every request leaves on time and waits at the server.
The results give correct replies within 100 ms, late ones, refusals, connections closed without a reply,
requests given up and requests never sent as separate numbers.

## Many open sockets

`http-bench burst` opens 10,000 connections and gets one reply on each right after it opened, so that
every one is an idle kept connection. Then all of them ask at once. There are three loads: one request on
each socket, ten in a row on each, and the same ten at a steady 10,000 requests per second in total, as
the control. Every run starts a new server process. The servers take turns, each round starts with
another one, and every second round runs in the opposite order.

Hirsel's server runs twice. Its manifest limits it to 1 GiB, and `std.http` reserves memory for every
connection, so that limit decides how many connections it takes: this is the result. The same program
with 40 GiB runs beside it and shows what the limit costs. The peers have no such setting. Every
container may use 2 GiB. Hirsel's server is told to take 64 connections more than the load has, and to
keep idle ones for a day.

A socket whose first reply is not right is closed and takes no part in the burst: its requests there
count as unsent, and its first request is in `primed`. A request is given up after 30 s. The receipt
`target/burst.json` has the first line of the first refused and of the first wrong reply, the server's
CPU time, resident memory and whether Hirsel's server used epoll or io_uring.

The `resident` readings distinguish opening the sockets from holding them idle. `before_kib` and
`all_open_kib` sample current RSS before opening and half a second after priming. At that second sample,
`opening_peak_kib` records the process high-water mark including startup. `idle_kib` samples current RSS
two seconds after the load with surviving sockets still open. `closed_kib` samples it two seconds after
closing them. These snapshots can include pages retained from opening. The final `peak_kib` covers the
whole process lifetime up to that reading, including opening, so it cannot isolate the peak of the
timed requests. None of these readings measures kernel socket memory.

What this does not show:

- when a server accepts a connection: the kernel completes it before that, and the client sees only the
  kernel
- the kernel's own memory for sockets, which is not part of a process's resident memory
- a comparison with equal queues for new connections: each server chooses the length itself. The receipt
  has it. The generator opens at most 256 sockets at a time, fewer than any of the queues takes
- 100,000 sockets: not measured. The local ports of one address allow about 60,000, and the program
  refuses more than 50,000

A run is rejected when its classes do not add up, when the generator needed more than 80% of its CPUs
from the first request to the last reply, or when the hypervisor took more than 10%. It is repeated up to
6 times. Errors of the server never reject a run.

## Rejected runs

A run says nothing about a server, and is kept in the receipt as rejected, when:

- the classes do not add up to the schedule
- the time the generator ran plus the time it was ready but had no CPU exceeds 80% of its CPUs
- the generator itself sent more than 1% of the requests over 1 ms late
- the hypervisor gave more than 10% of the time of the server's CPU, or of the generator's CPUs, to
  other machines
- a connection was not [what the workload asks for](#with-tls), or there was none

A rejected run is repeated, up to 8 runs. A run that counts but misses the objective is repeated
once, so one disturbance of the machine does not end a search. Runs that the hypervisor disturbed
are not among the 8: there may be 40 of them. This holds for every server. If no run counts, the
round is undecided for that server: it is not in the median, and the results say how many rounds
were decided. The common rate is repeated the same way until a run counts.

A trial round on the measured machine showed that one repetition was too few there. The number was
raised before the reported rounds; the objective and the reasons for rejection stayed as they were.

Round 0, the limit on the hypervisor's share and the servers taking turns within a workload are newer
than the HTTP/1.1 results without TLS. They were added before the first reported round with TLS. The
receipt has the machine's load and the stolen share of every run.

A first HTTP/2 measurement stopped in its fourth round, when the connection to the machine ended. Its
log led to one change of the generator: a connection that failed under overload also lost its session,
so the next one made a full handshake and the run was rejected instead of failed. No HTTP/1.1 run was
rejected for that. The HTTP/2 rounds then began again from the start.

## Allocations

`http-bench allocations` counts how many blocks and bytes Hirsel's servers allocate for one correct reply.
It is no latency or throughput run: every allocation is recorded with its place in the source, so the
servers are slow. Do not add its numbers to counters from `hirsel prof stages`, which are for one task
where these are for the whole process.

A capture (`hirsel prof run --mem --set host.prof.mem_rate=1`) begins with the process and gives totals
without times. So each workload runs twice, each time with a new server, the same start and warm-up, and
100 or 400 ms under load. What the longer run has more, divided by the correct replies it has more, is
the number for one reply. The rest, `blocks_besides` and `bytes_besides`, is the start, the connections
and the end. At most 16 connections are open, in a closed loop. New connections come at 200 a second for
500 or 2,000 ms, and there a reply's number includes its connection.

A server ends only when it is killed, and then a capture has no final totals. So the servers run from
copies with another entry, [stoppable/](stoppable/), which ends the program at SIGTERM.

Two controls run with every use:

- [allocating-server/](allocating-server/) copies each reply through five new lists of 4,096 bytes. The
  captures have to show the ten blocks and 20,640 bytes more per reply that these are, or nothing is
  reported.
- 1,000 requests a second for the same time, without and with a pause of 2 s before the measured part.
  The difference is what the pause adds: what timers allocate during it, and what the server freed on
  the 16 idle connections and allocates again for the first requests afterwards. It is not what open
  connections allocate while nobody asks.

Over HTTP/3 a number also depends on how replies fall into packets and on timers, so two uses differ by up
to a quarter. The others repeat within a few percent.

A capture with a lost record, without any event, without final totals, or with one wrong or missing
reply counts for nothing. The workload runs again, three times at most. After that its numbers are
`null`, with the reason: unknown, not zero.

The captures do not show the kernel's memory such as socket buffers, what C code gets from the C library,
thread stacks and mapped files, or which connection or task allocated. They show allocated bytes, not
copied ones, and nothing about the peers. Error replies and slow readers are not among the workloads.

## Checks

`http-bench check` runs TechEmpower's own validators, unchanged, and small exact loads against all three
servers. It then shows that the checks refuse a wrong byte, a short body, a wrong header, an HTTP/1.0
reply, an old date, a dropped reply, a 503 and an overloaded generator. It has no limit on speed.
A small burst with 200 sockets has to get every reply from every server, and two more, against servers
that drop or refuse one reply on each of 16 connections, have to count exactly that.

With TLS it runs every workload, small, against every server, and h2load against each. It then shows
that a run does not count when HTTP/2 is asked of a server with only HTTP/1.1, HTTP/3 of a server with
only HTTP/2, a session of a server that gives none, or when the certificate is another one.

With one changing header it runs every workload against every server too, and a closed loop. Servers with
one fault each then answer an eighth of the requests with the variant of the request before, with a
value that differs only in its last byte, or with the right header twice, over HTTP/1.1 and HTTP/2. Over
HTTP/2 one also swaps the replies of two streams. Every one of these replies has to be noticed. Right
replies that come in another order than the requests have to pass.

At the common rate without TLS, [wrk2](https://github.com/giltene/wrk2) repeats each load as a second opinion on
rate and latency. Its timers work in whole milliseconds, so its median is about 1 ms higher.
