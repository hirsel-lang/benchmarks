# Method

## What runs

| Server | Source | Settings that matter |
|---|---|---|
| Hirsel `std.http` | [server/main.hirsel](server/main.hirsel) | One worker, 512 connections, otherwise the library's defaults |
| Go `net/http` | TechEmpower's `go-std` entry, unchanged | One CPU, so `GOMAXPROCS` is 1; `GOAMD64=v3` as in its Dockerfile |
| H2O | TechEmpower's `h2o` entry, unchanged | `-t1`, `-O3 -march=native` as in its Dockerfile, no database |

[pins.json](pins.json) fixes the compiler, the TechEmpower commit, wrk2, the Python packages of the
validators and the digest of each base image. The Dockerfiles also install Ubuntu packages, which
are whatever Ubuntu serves on the day of the build. The receipt records the image IDs.

TechEmpower archived its project in March 2026. The pin is its last commit.

Every server runs in a container with one CPU, 2 GiB of memory, the host's network and the
privileges and file limit TechEmpower gives its containers. The generator has other physical cores.
Everything uses the loopback interface of one machine.

## Requests

`/plaintext` is requested with 16 requests per batch on each connection, `/json` one at a time, with
TechEmpower's request headers. Both use 256 connections, TechEmpower's lowest plaintext level and its
second highest JSON level. `/json` encodes an object for every request.

The load differs from TechEmpower's. Theirs sends the next request when the last one is answered;
this one sends on a schedule. So no number here compares with a TechEmpower result.

## The generator

[tool/load.hirsel](tool/load.hirsel) is one program for all servers. Each batch is due at a fixed
time. A connection that still waits for replies sends its next batch late, and latency counts from
the due time, so a slow server cannot hide by slowing the generator down.

Every scheduled request ends in exactly one class:

- correct within 100 ms of its due time; only these count as goodput
- correct but later
- wrong
- refused: status 429 or 503
- ambiguous: sent, but the connection broke or 2 s passed without a reply
- never sent, because no connection was available within 2 s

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
for 5 s. If it does not, the rate drops by 3% and tries again. The reported number is the goodput of
that 5 s run. Each round starts a new server process, and each round starts with another server.

## Common rate

All servers then get the same rate: half of the slowest server's median. Latency, CPU time and
instructions come from these 10 s runs. `perf stat` counts the server's instructions from before the
first request until after the last, warm-up included.

## Rejected runs

A run says nothing about a server, and is kept in the receipt as rejected, when:

- the classes do not add up to the schedule
- the time the generator ran plus the time it was ready but had no CPU exceeds 80% of its CPUs
- the generator itself sent more than 1% of the requests over 1 ms late

A rejected run is repeated, up to 8 runs. A run that counts but misses the objective is repeated once,
so one disturbance of the machine does not end a search. This holds for every server. If all 8 are
rejected, the round is undecided for that server: it is not in the median, and the results say how
many rounds were decided. The common rate is repeated the same way until a run counts.

A trial round on the measured machine showed that one repetition was too few there. The number was
raised before the reported rounds; the objective and the reasons for rejection stayed as they were.

## Checks

`http-bench check` runs TechEmpower's own validators, unchanged, and small exact loads against all three
servers. It then shows that the checks refuse a wrong byte, a short body, a wrong header, an HTTP/1.0
reply, an old date, a dropped reply, a 503 and an overloaded generator. It has no limit on speed.

At the common rate, [wrk2](https://github.com/giltene/wrk2) repeats each load as a second opinion on
rate and latency. Its timers work in whole milliseconds, so its median is about 1 ms higher.
