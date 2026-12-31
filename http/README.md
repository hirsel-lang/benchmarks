# HTTP

[Hirsel](https://github.com/hirsel-lang/hirsel)'s standard HTTP server beside
[Axum](https://github.com/tokio-rs/axum), Go's `net/http` and [H2O](https://github.com/h2o/h2o), on two
tests from
[TechEmpower's FrameworkBenchmarks](https://github.com/TechEmpower/FrameworkBenchmarks): `plaintext`,
with 16 pipelined requests, and `json`, both over HTTP/1.1. The same two replies are also compared
[with TLS](#with-tls), over HTTP/1.1, HTTP/2 and HTTP/3. The `echo` suite adds a small POST JSON
workload adapted from [`jamesward/http_benchmarks`](https://github.com/jamesward/http_benchmarks) at
commit `7b8d97f7b619bd6a5d20849fc0b032d07b71f99a` (Apache-2.0).

**Status: local only.** These are not TechEmpower results and cannot be compared with them. The Axum,
baseline Go and H2O programs, their build settings and the validators are TechEmpower's, unchanged.
The adapted echo suite uses the local Go peer described below. The load
generator is ours: it sends on a schedule and gives every request exactly one outcome.

## Check it

You need x86-64 Linux with AVX2 and at least four logical CPUs, Docker with buildx, `curl`, `git`,
Python 3, and the Hirsel release in [pins.json](pins.json) as `hirsel` on your `PATH`.
[Get it](#get-the-pinned-hirsel) if you have another one or none. From this directory:

```sh
hirsel build --release --locked tool --grant Exec=host -o target/http-bench
target/http-bench check
```

`Exec=host` lets the program run any command as you. It needs that for Docker, `git`, `curl`,
Python, `taskset`, `perf`, `ss` and `hirsel` itself.

The program refuses to start its work with another Hirsel than the pinned one, or if it was not built
by the pinned one from the sources here. Then it fetches everything else in pins.json, builds the
servers, and checks:

- each server without TLS with TechEmpower's own validators
- 4,000 replies per server and test, every byte of each, and 200 on new connections
- 800 replies on 200 connections that all ask at once
- on every connection with TLS: protocol, TLS version, cipher, key exchange, certificate, and whether
  it resumed a session
- with h2load, that another client gets the same from every server with TLS
- the same for eight routes whose replies differ in [one header](METHOD.md#one-changing-header), over all
  four kinds of connection
- that the checks refuse a wrong byte, a short body, a wrong header, an HTTP/1.0 reply, an old date,
  a dropped reply, a 503, an overloaded generator, another certificate, a server that falls back
  from HTTP/3 to HTTP/2 or from HTTP/2 to HTTP/1.1, and a reply that belongs to another request

A run uses the ports from 28480 to 30479. Give a second one on the same machine `--port 30480`.

The first run takes 10 to 30 minutes, most of it building H2O twice, h2load and Axum. `check --no-axum`
leaves Axum out.

If `hirsel build` stops without a message, with exit status 136, look at `/etc/nsswitch.conf`: this
Hirsel crashes when `mdns4_minimal` comes before `dns` under `hosts`.

## Measure it

New connections use up local ports, and with the usual range the generator runs out of them at about
14,000 connections per second, before the servers do. So widen the range first, and keep the servers'
own ports out of it. The program refuses to measure otherwise. Both settings last until the next start
of the machine:

```sh
sudo sysctl -w net.ipv4.ip_local_reserved_ports=8000,28000-29999 net.ipv4.ip_local_port_range="1024 65535"
```

Then:

```sh
taskset -c 2-7 target/http-bench measure --server-cpu 0
```

This compares the servers with their defaults. With `--matched`, Hirsel's server gets the same wide
connection and idle limits as its peers.

With TLS:

```sh
taskset -c 2-7 target/http-bench measure --server-cpu 0 --protocols h1
taskset -c 2-7 target/http-bench measure --server-cpu 0 --protocols h2
taskset -c 2-7 target/http-bench measure --server-cpu 0 --protocols h3
```

With [one changing header](METHOD.md#one-changing-header), not measured yet:

```sh
taskset -c 2-7 target/http-bench measure --server-cpu 0 --suite vary --protocols plain,h1,h2,h3
```

Each of these takes an hour or more and overwrites `target/measurements.json`.

The adapted POST workload can be checked and measured with two plain HTTP/1.1 rows at 100 and 400
connections:

```sh
target/http-bench check
target/http-bench measure --server-cpu 0 --suite echo --protocols plain
```

Each request is `POST /ping` with `{"message":"hello"}` or `{"message":"world"}`. The response is
JSON with the same message and `"status":"ok"`, and requests are capped at 1 KiB. The suite compares
Hirsel with a separately built Go `net/http` peer from [go-tls/main.go](go-tls/main.go). No upstream
benchmark server is executed.

With [many open sockets](METHOD.md#many-open-sockets) that all ask at once, not measured yet:

```sh
ulimit -n 200000
taskset -c 2-7 target/http-bench burst --server-cpu 0 --sockets 10000
```

This writes `target/burst.json`.

`taskset` sets the generator's CPUs. The program refuses CPUs on the server's physical core; keep
other work off that core too. It runs 5 rounds, or as many as `--rounds` says, and writes
`target/measurements.json` with the CPUs both sides really had. `perf` is needed for instruction
counts. [METHOD.md](METHOD.md) explains each number, and when a run is rejected.

## Count allocations

```sh
target/http-bench allocations --protocols plain,h1,h2,h3
```

This prints the blocks and bytes that Hirsel's servers allocate for each correct reply, and the places in
the source that allocate most of them, and writes `target/allocations.json`. It takes one to three
minutes and needs no free CPU, since it measures no time. `--suite vary` counts the workloads with
[one changing header](METHOD.md#one-changing-header). [METHOD.md](METHOD.md#allocations) says how it
counts and what it cannot see.

## Get the pinned Hirsel

Only if `hirsel version` does not show the commit in pins.json. This also needs `jq`, and changes
`PATH` for this shell only:

```sh
mkdir -p target/hirsel
curl -fsSL "$(jq -r .hirsel.url pins.json)" -o target/hirsel.tar.gz
echo "$(jq -r .hirsel.sha256 pins.json)  target/hirsel.tar.gz" | sha256sum -c &&
  tar -xzf target/hirsel.tar.gz -C target/hirsel
export PATH="$PWD/target/hirsel:$PATH"
```

## Local results

One run on a virtual machine with 8 AMD EPYC CPUs, on 2026-12-24: 5 rounds, 256 connections, one CPU
for the server and 6 for the generator, over loopback. The hypervisor gave 2.2% of the CPU time to
others, in bursts, so the spread is wide. It also hides which CPUs share a physical core.
[measurements.json](results/epyc-vm/measurements.json) has every run, from commit `336c56941e`.

**Highest rate with 99% of replies within 10 ms**, in correct replies per second: median, and lowest
to highest round.

| | Hirsel `std.http` | Go `net/http` | H2O |
|---|---:|---:|---:|
| `plaintext`, 16 pipelined | 99,915 (0 to 137,046) | 107,116 (92,972 to 145,273) | 263,339 (212,544 to 304,652) |
| Rounds decided | 4 of 5 | 5 of 5 | 4 of 5 |
| `json` | 64,057 (42,582 to 79,434) | 74,970 (44,546 to 110,252) | 169,632 (110,226 to 206,738) |
| Rounds decided | 4 of 5 | 5 of 5 | 5 of 5 |

H2O is ahead of Hirsel in every decided round. Hirsel's medians are below Go's, but the ranges
overlap, so that comparison is undecided. The 0 is a round in which Hirsel met the objective for 1 s
at 144,263 requests/s but for 5 s at none of the 12 rates tried, down to 103,187.

**The same rate for all**, 53,000 requests/s for `plaintext` and 32,000 for `json`: medians of 5 runs
of 10 s. Every request in them was answered correctly and on time. The plaintext rate is slightly
above half of the slowest median: with 4 decided rounds, that version of the program took the higher
of the two middle ones, and it now takes their mean.

| | Hirsel `std.http` | Go `net/http` | H2O |
|---|---:|---:|---:|
| `plaintext`: p50 / p95 | 0.14 / 0.21 ms | 0.14 / 0.23 ms | 0.11 / 0.15 ms |
| `plaintext`: p99 / p99.9 | 0.27 / 1.62 ms | 0.36 / 2.20 ms | 0.19 / 1.16 ms |
| `plaintext`: server CPU per request | 7.8 µs (7.0 to 8.4) | 8.3 µs (6.8 to 8.4) | 3.4 µs (3.0 to 3.5) |
| `json`: p50 / p95 | 0.04 / 0.08 ms | 0.04 / 0.09 ms | 0.04 / 0.08 ms |
| `json`: p99 / p99.9 | 0.10 / 1.61 ms | 0.30 / 0.70 ms | 0.09 / 0.12 ms |
| `json`: server CPU per request | 13.9 µs (11.8 to 17.3) | 12.5 µs (10.7 to 13.6) | 6.3 µs (5.0 to 7.8) |

**Peak memory** over the searches, overload included: Hirsel 54 MiB (30 to 60), Go 22 MiB, H2O
17 MiB.

wrk2 held the same rates against all three servers, within 1.3%.

91 of 610 runs were rejected because the generator was late: 73 with Hirsel, 16 with H2O and 2 with
Go. 84 of them were in the first round, when the whole machine was slow and Hirsel went first. The
receipt keeps them. [trial.json](results/epyc-vm/trial.json) is the round that led to more
repetitions, as [METHOD.md](METHOD.md#rejected-runs) explains; its highest rates are the generator's
limits, not the servers'.

## With TLS

An adaptation, since TechEmpower has no such tests: the same two replies over HTTP/1.1, HTTP/2 and
HTTP/3, on kept connections, with 100 streams on each connection, and on new connections with a full
and with a resumed handshake. Hirsel's server uses the public `std.http`, `h2` and `h3` libraries.
H2O is the peer for all three protocols, Go's `net/http` for HTTP/1.1 and HTTP/2.

Every server uses TLS 1.3 with `TLS_AES_128_GCM_SHA256`, X25519 and the same ECDSA P-256 certificate.
The generator checks this on every connection. [METHOD.md](METHOD.md) has the workloads and the rules.

Not measured yet.

## Not covered yet

- Instructions per request: this virtual machine does not count them
- More than one server CPU, more than 256 connections, and a real network between two machines
- Uploads and larger bodies
- Resumed connections to Hirsel over HTTP/1.1 and HTTP/2: its servers give no sessions there
- TechEmpower's database tests
