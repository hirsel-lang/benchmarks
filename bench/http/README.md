# HTTP service benchmark

`workload.json` measures Hirsel's HTTP service and its Go twin under one open-loop load
generator, through the portable runner:

```sh
bash hirsel-perf/run --workload PATH/TO/bench/http
```

It needs Python 3, at least two physical cores in the runner's CPU affinity mask and a Go 1.26
toolchain. The server uses the first allowed processor. The load generator uses up to four others
outside that physical core. For a machine without Go, run
`python3 portable.py peers` first: it leaves the static Go programs in `bin/`, and the workload
uses them.

| Row | Route | Reported |
|---|---|---|
| `plaintext` | `/plaintext` | knee, p50 and p99 at half the knee |
| `bulk-100k` | `/bulk` | the same |
| `counter-fsync` | `/store/fsync-per-tx` | the same |
| `counter-group` | `/store/group-commit` | the same |
| `soak-15m` | `/plaintext` at 2,000/s, Hirsel only | resident-set growth and p99 |

The server runs one worker. A measured rate fails if any reply is wrong or dropped, or if fewer
than 99% finish in the arrival window. The knee search also stops with an error if the generator
uses more than 80% of its processors.

The knee search doubles the offered rate until a step fails and then narrows the bracket to 10%.
A step passes when every reply is valid, at least 99% complete before the arrival window ends,
and p99 is at most three times the low-rate p99.

The soak fails when the smallest resident set of its last tenth exceeds the median of its first
tenth by more than 5%.

Hirsel serves the plaintext, JSON and bulk routes on the connection task with a 65,536-step
limit per handler. It encodes JSON on every request. The counter handlers can wait and run on
their own tasks.

Each counter request makes one read and one update on the counter's owner over a loopback
connection. Hirsel reuses a Store reader, takes a fresh snapshot for each read and commits a
transaction for each update. Go rewrites a 16-byte value and complement and refuses torn records
on reopen. Every trial starts a fresh counter.

| Server option | Load client route | Durability before any reply |
|---|---|---|
| default | `-route store/fsync-per-tx` | One Store durability barrier or file sync per transaction |
| `--group-commit` | `-route store/group-commit` | One barrier or sync covering up to 64 queued transactions |

`/bulk` sends 100,000 deterministic bytes, more than the server's writer buffer. Byte `i` is
`33 + i * 2654435761 / 65536 % 94` in integer arithmetic. Hirsel sends one shared `Arc[Bytes]`.

## Load generator

The generator schedules arrivals at fixed intervals over persistent connections and starts each
timer at the scheduled send. A full queue drops the arrival. It checks the status, headers and
every body byte. `Total` counts every complete response with warmup, and `Invalid` the failures
where a reply arrived but was wrong.

A timerfd paces the arrivals, because `time.Sleep` rounds to a whole millisecond once the
generator is idle and would send 20,000/s as bursts of 20. `SendP99NS` reports how late requests
left; compare runs only while it is small beside their latencies.

`-route raw/N` is the loopback TCP control for the HTTP rows in Hirsel's
`tools/perf/suites/http.hirsel`. It sends the same arrival schedule over bare
TCP to `netload/serve tcp` (`core/programs/wire/netload.hirsel`) using that
server's framing. The request is the sequence number and N, and the reply is
the sequence number followed by N bytes, where byte j is (j*7+3)%251. Each
reply's sequence number and every body byte are checked.

`-protocol h2` and `-protocol h3` send the same schedule over `-connections` TLS 1.3 connections
with `-streams` concurrent requests each. Handshakes finish before the schedule starts and a lost
connection is never replaced. An h2 connection never carries more requests than the server
admits, because Go's client deadlocks past that ([golang/go#70809](https://github.com/golang/go/issues/70809)).
`InFlight` reports what it carried: compare two h2 servers only where it is equal. `nginx.conf` is the matched peer for all three protocols. Results
name the reply's Server header and the negotiated TLS parameters.

Run `go test ./...` from `bench/http/go` to check the generator and the Go server.
