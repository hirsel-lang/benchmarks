# HTTP

[Hirsel](https://github.com/hirsel-lang/hirsel)'s standard HTTP server beside Go's `net/http` and
[H2O](https://github.com/h2o/h2o), on two tests from
[TechEmpower's FrameworkBenchmarks](https://github.com/TechEmpower/FrameworkBenchmarks): `plaintext`,
with 16 pipelined requests, and `json`, both over HTTP/1.1.

**Status: local only.** These are not TechEmpower results and cannot be compared with them. The Go
and H2O programs, their build settings and the validators are TechEmpower's, unchanged. The load
generator is ours: it sends on a schedule and gives every request exactly one outcome.

## Check it

You need x86-64 Linux with AVX2, Docker with buildx, `curl`, `git`, Python 3, and the Hirsel release
in [pins.json](pins.json) as `hirsel` on your `PATH`. [Get it](#get-the-pinned-hirsel) if you have
another one or none. From this directory:

```sh
hirsel build --release tool --grant Exec=host -o target/http-bench
target/http-bench check
```

`Exec=host` lets the program run any command as you. It needs that for Docker, `git`, `curl`,
Python, `taskset`, `perf` and `hirsel` itself.

The program refuses to start its work with another Hirsel than the pinned one, or if it was not built
by the pinned one from the sources here. Then it fetches everything else in pins.json, builds the
servers, and checks:

- each server with TechEmpower's own validators
- 4,000 replies per server and test, every byte of each
- that the checks refuse a wrong byte, a short body, a wrong header, an HTTP/1.0 reply, an old date,
  a dropped reply, a 503 and an overloaded generator

The first run takes several minutes, most of it building H2O.

## Measure it

```sh
taskset -c 2-7 target/http-bench measure --server-cpu 0
```

`taskset` sets the generator's CPUs. The program refuses CPUs on the server's physical core; keep
other work off that core too. It runs 5 rounds, or as many as `--rounds` says, and writes
`target/measurements.json` with the CPUs both sides really had. `perf` is needed for instruction
counts. [METHOD.md](METHOD.md) explains each number, and when a run is rejected.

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

Not measured yet.

## Not covered yet

- More than one server CPU, more than 256 connections, and a real network between two machines
- HTTP/2, HTTP/3, TLS, uploads and larger bodies
- TechEmpower's database tests
