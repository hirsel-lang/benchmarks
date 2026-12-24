# HTTP

[Hirsel](https://github.com/hirsel-lang/hirsel)'s standard HTTP server beside Go's `net/http` and
[H2O](https://github.com/h2o/h2o), on two tests from
[TechEmpower's FrameworkBenchmarks](https://github.com/TechEmpower/FrameworkBenchmarks): `plaintext`,
with 16 pipelined requests, and `json`, both over HTTP/1.1.

**Status: local only.** These are not TechEmpower results and cannot be compared with them. The Go
and H2O programs, their build settings and the validators are TechEmpower's, unchanged. The load
generator is ours: it sends on a schedule and gives every request exactly one outcome.

## Check it

You need x86-64 Linux with AVX2, Docker with buildx, `curl`, `git`, `jq`, `make` and Python 3.

```sh
make check
```

This fetches everything in [pins.json](pins.json), builds the servers, and checks:

- each server with TechEmpower's own validators
- 4,000 replies per server and test, every byte of each
- that the checks refuse a wrong byte, a short body, a wrong header, an HTTP/1.0 reply, an old date,
  a dropped reply, a 503 and an overloaded generator

The first run takes several minutes, most of it building H2O.

## Measure it

```sh
make measure SERVER_CPU=0 LOAD_CPUS=2-7
```

Give the generator CPUs on other physical cores than the server's, and leave the server's sibling
CPU idle. It writes `target/measurements.json`. `perf` is needed for instruction counts.
[METHOD.md](METHOD.md) explains each number, and when a run is rejected.

## Local results

Not measured yet.

## Not covered yet

- More than one server CPU, more than 256 connections, and a real network between two machines
- HTTP/2, HTTP/3, TLS, uploads and larger bodies
- TechEmpower's database tests
