# Method

`make bench` runs the challenge's unmodified `bench/load.js` once against a fresh copy of its
database and writes `receipt.json`, `k6.json` and `server.json` to `RESULT`. [load.js](load.js)
only asks k6 to report each route and status as well.

```sh
make bench USERS=2500 SERVER_CPU=0 LOAD_CPUS=1-7 RESULT=results/my-machine/users-2500
```

It needs a systemd user session. `USERS` is the number of simulated users. Each user loads the
feed, opens a post, sometimes likes it or writes one, and pauses for 3 to 15 seconds between
steps. The defaults are the challenge's 60-second ramp and 5-minute hold.

## What qualifies

A receipt has `qualified: true` when all of these hold:

- p95 is under 500 ms, p99 is under 1,000 ms and under 1% of requests failed, as in the challenge
- the ramp was 60 seconds and the hold 5 minutes
- the server was still running at the end
- the benchmark's source matched its commit
- the pinned compiler built the server

`make bench` first runs `make sqlite`, so the server's SQLite archive matches a build from source.
The receipts from commit `80651f0` are older. Their server linked an archive that the Makefile
compiled from the same source with the machine's own LLVM.

A shorter run is a probe and never qualifies.

## Comparing two servers

`make routes` runs each route on its own from 64 clients that never pause, and prints the
server's user and system CPU time per request in microseconds and p99 in milliseconds. This is
the cost of a request on an open connection. In the challenge's load most requests also open
one, because users pause for longer than the server's idle limit.

`HIRSEL` selects another compiler, and changing it rebuilds the server:

```sh
make routes HIRSEL=/path/to/hirsel RESULT=results/candidate
```

Compare two servers at a load that both pass, on the same CPUs, in the order A, B, B, A. When a
server runs out of CPU, requests wait, connections stay open longer and reach the limit, and the
share of failures varies widely between runs of the same server. It can't rank two servers.

## Differences from the challenge's machine

These are local results, not challenge scores. The challenge runs the server on a DigitalOcean
droplet with one shared virtual CPU and 2 GB for the whole system, with the load generator on
other machines.

Here both run on one computer. The server is held to one logical CPU, 2 GB and no swap, and the
load generator to other CPUs. Requests use the loopback interface, so there is no network
delay. The CPU may be much faster than the droplet's, and other programs may be running on the
machine.

## Comparison with Go and Axum

This compares the server built with the pinned release with two of the challenge's own submissions
at the pinned commit: `go-nethttp-tbsvttr` (Go 1.27.1) and `rust-axum-tbsvttr` (Rust 1.93.0). All
ran on one 8-CPU AMD EPYC virtual machine on 24 December 2026. Each server had one CPU, 2 GB and no
swap, and k6 had six other CPUs. All pass the challenge's 42 checks. These runs didn't use
`make bench`, so they have no qualifying receipt. The app was at `b789017`, whose SQLite package
hands every query to a helper thread. It has since moved to one that doesn't.

CPU time per request at 10,000 users, the mean of two one-minute holds in the order A, B, B, A:

| Server | User | System | Total | Instructions |
|---|---|---|---|---|
| Hirsel, pinned release | 220 µs | 206 µs | 426 µs | 615,000 |
| Go | 202 µs | 112 µs | 314 µs | 423,000 |
| Axum | 104 µs | 82 µs | 186 µs | 260,000 |

The Hirsel server closes idle connections after 250 ms, so nearly every request opens one. In these
runs Go and Axum kept all 10,000 open, so the servers didn't do the same work.

The pinned release passed the full test at 17,000 and 23,000 users, and in one of two runs at
20,000. Go passed every run up to 29,000, the most it was given, and Axum every run up to 32,000.
In the failed run 1.9% of requests failed and p99 was 3.7 s.

## Comparison with Axum on the main branch

This compares the server built with Hirsel's main branch with `rust-axum-tbsvttr`, and gives both
the same work: connections that stay open, or a new one for each request. The compiler is commit
`0c27ffd548` plus the change that landed as `3de618b890`, and the app is at `b8d63f0`. No release has
these changes yet. The app passes the 42 checks. After five `kill -9`s under load, all 48,965 posts
it had acknowledged were in the database.

The runs are from 25 December 2026 on two computers with an Intel i9-13900. Each server had one
logical CPU, 2 GB and no swap. [runs.json](results/comparison/runs.json) has every run under
`axum_and_main`, with how busy the server's CPU, the other thread of its core and the load
generator's CPUs were. No request failed except where the text says so.

CPU time per request in µs for each route on its own, from 64 clients that never pause. The figures
are medians of four runs on open connections and two with new ones, on an otherwise quiet computer:

| Route | Axum, open | Hirsel, open | Axum, new | Hirsel, new |
|---|---|---|---|---|
| `GET /health` | 4.7 | 7.2 | 12.7 | 24.0 |
| `GET /nope` | 4.2 | 6.0 | 12.5 | 21.0 |
| `GET /feed` | 21.8 | 25.6 | 28.4 | 45.0 |
| `GET /posts/:id` | 7.8 | 12.8 | 16.1 | 33.1 |
| `POST /posts/:id/like` | 20.6 | 24.8 | 28.1 | 46.8 |
| `POST /posts` | 12.4 | 13.2 | 20.4 | 34.0 |

`GET /nope` is a 404 that runs no SQL. The clients kept a server's CPU 41% to 78% busy, and in the
fastest routes the generator's CPUs were 90% busy, so these runs don't show the most requests a server
can answer.

- On open connections Hirsel uses 7% more CPU than Axum for `POST /posts`, 17% more for the feed
  and 21% more for a like. The difference is 1 to 5 µs on every route.
- A new connection costs Axum 7 to 8 µs and Hirsel 15 to 22 µs. This is the largest difference.
- The submission opens its database with `locking_mode=EXCLUSIVE`, so no other process can read it
  while the server runs. This app doesn't. Two runs of each with that setting and Axum's cache size
  showed no difference larger than the one between two runs of the same build.

The challenge's users at 10,000, for one minute, with the order of the servers balanced:

| | Axum | Hirsel |
|---|---|---|
| CPU per request, open connections | 33 to 80 µs | 48 to 142 µs |
| CPU per request, new connections | 38 and 86 µs | 73 and 156 µs |
| Instructions per request, open connections | 272,000 | 378,000 |
| Peak memory, open connections | 265 MB | 224 MB |

The CPU is under 15% busy here and changes its clock speed, which is why the times vary so much. Their
order never did: in each pair of neighbouring runs Hirsel used 1.5 to 1.9 times as much. A connection
that has been idle for a second gives up its task, and the next request has to start one.

An idle connection takes 6.9 KB in the Hirsel server and 20.7 KB in Axum, measured with 10,000 open.

### The full test

The challenge's unmodified load, with its 60-second ramp and 5-minute hold. The three servers ran at
the same time on their own cores with their own load CPUs, and changed places after each round. Other
programs were running on this computer. "Kept open" is `MAX_CONNECTIONS=60000` and
`IDLE_TIMEOUT_MS=75000`.

| Users | Server | Passed | CPU per request | p99 | Peak memory |
|---|---|---|---|---|---|
| 20,000 | Axum | 3 of 3 | 44 to 48 µs | 1.1 to 1.7 ms | 566 to 578 MB |
| 20,000 | Hirsel, defaults | 3 of 3 | 100 to 106 µs | 0.9 to 1.8 ms | 139 to 150 MB |
| 20,000 | Hirsel, kept open | 3 of 3 | 86 to 90 µs | 1.2 to 1.9 ms | 407 to 426 MB |
| 29,000 | Axum | 3 of 3 | 37 to 41 µs | 1.8 to 2.3 ms | 811 to 817 MB |
| 29,000 | Hirsel, defaults | 3 of 3 | 80 to 91 µs | 1.6 to 47.0 ms | 177 to 385 MB |
| 29,000 | Hirsel, kept open | 3 of 3 | 69 to 72 µs | 1.8 to 3.1 ms | 549 to 557 MB |

All of them answered the same 1,870 or 2,710 requests per second, because the users set the pace. In
one run at 29,000 users with the defaults, 0.04% of requests failed. A request took up to 1.2 s in
that run, long enough for new connections to reach the limit of 4,000. The highest count seen was
2,747, but it was read only every 3 seconds. With connections kept open, no request failed.

These runs don't show how many users either server can take.

### Keeping connections open

With the pinned release, the defaults of 4,000 connections and 250 ms are the safer choice. An open
connection takes about 65 KB there. An earlier build of the main branch with the same cost used 1.8 GB
at 26,000 users, and Linux killed it at 29,000 for exceeding 2 GB.

Main now holds 29,000 open connections in about 550 MB. Keeping them open used 13% to 22% less CPU per
request than the defaults and refused nothing, so a server built with it should set the two values
above. The defaults can change once a release has these changes.

## What the pinned Hirsel release adds

Every figure above includes these costs and limits of the release in [pins.json](pins.json):

- A C call that may wait goes through a helper thread when the program has other tasks. Every
  SQLite call was declared as one that may wait, because it can read the disk. The release
  wakes every idle helper for each call, so a request cost about five thread switches. The SQLite
  package that the app uses now makes this call for writes, for reads that are long or need the
  disk, and for one short read in many.
- The scheduler's work to queue a task grows with the number of open connections.
- To accept a connection, `std.http` looks at every slot, and there are `MAX_CONNECTIONS` of them.
- The kernel's work to map memory grows with the number of open connections, because each one's
  stack leaves a gap that Linux tries and refuses. With 10,000 idle connections the server spent
  most of its CPU there and requests failed.
- A Hirsel program may open TCP sockets with 2 GiB of kernel buffers in all, and each socket counts
  with the kernel's default size even when it uses less. With Linux's usual defaults, a process
  that holds 14,562 connections closes every further one at once.
- A connection that reaches its idle limit gets a 408 response before it closes. A client that is
  just sending its next request can take that as the answer.

These make idle connections expensive, so the defaults close them after 250 ms. Hirsel's main branch
has fixed all six, and no release has the fixes yet. A call that goes through a helper still costs
two thread switches there, and waiting writes share one such call.

## Metrics

| Name | Meaning |
|---|---|
| `users` | Simulated users during the hold |
| `requests`, `request_rate` | All requests, and their average rate including the ramps |
| `latency_p95`, `latency_p99`, `latency_max` | `http_req_duration` from k6, for the whole run |
| `failed_ratio` | Share of requests k6 counted as failed |
| `server_cpu_per_request` | The server's CPU time, startup and connection handling included, divided by requests |
| `server_user_per_request`, `server_system_per_request` | The same time split into the program's own and the kernel's |
| `connections_peak` | Most connections open at once, sampled every 5 seconds |
| `server_memory_peak` | Peak memory of the server's control group, page cache included |
| `host_load1_before` | The machine's 1-minute load average before the run |

The receipt also has the latency of each route in `routes`, and the number of answers with each
status in `statuses`. Status 0 is a request that got no answer.
