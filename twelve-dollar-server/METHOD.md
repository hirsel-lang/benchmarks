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

This compares the same server source built with the pinned release and with Hirsel's main branch,
and two of the challenge's own submissions at the pinned commit: `go-nethttp-tbsvttr` (Go 1.27.1)
and `rust-axum-tbsvttr` (Rust 1.93.0). All four ran on one 8-CPU AMD EPYC virtual machine on
24 December 2026. Each server had one CPU, 2 GB and no swap, and k6 had six other CPUs. All four
pass the challenge's 42 checks.

The main-branch compiler is commit `c14addfea7` plus the change that landed as `43a84320c6`. The app
is at `b789017`, whose SQLite package hands every query to a helper thread. The app has since moved
to a package that runs short reads without one. [runs.json](results/comparison/runs.json) has every run. These runs didn't use
`make bench`, so they have no qualifying receipt.

CPU time per request at 10,000 users, the mean of two one-minute holds in the order A, B, B, A:

| Server | User | System | Total | Instructions |
|---|---|---|---|---|
| Hirsel, pinned release | 220 µs | 206 µs | 426 µs | 615,000 |
| Hirsel, main branch | 178 µs | 176 µs | 354 µs | 402,000 |
| Go | 202 µs | 112 µs | 314 µs | 423,000 |
| Axum | 104 µs | 82 µs | 186 µs | 260,000 |

Both Hirsel builds close idle connections after 250 ms, so nearly every request opens one. In these
runs Go and Axum kept all 10,000 open.

CPU time per request in µs for each route on its own, on an open connection and on a new one:

| Route | Pinned | Main | Go | Axum |
|---|---|---|---|---|
| `GET /health` | 45, 123 | 50, 98 | 28, 78 | 13, 40 |
| `GET /feed` | 92, 207 | 94, 130 | 102, 115 | 61, 70 |
| `GET /posts/:id` | 71, 171 | 59, 116 | 46, 84 | 22, 52 |
| `POST /posts/:id/like` | 149, 213 | 95, 158 | 87, 126 | 67, 83 |
| `POST /posts` | 80, 164 | 70, 114 | 63, 83 | 36, 61 |

Runs of the full test that met the challenge's limits, with its 60-second ramp and 5-minute hold:

| Users | Hirsel, pinned | Hirsel, main | Go | Axum |
|---|---|---|---|---|
| 17,000 | 1 of 1 | | | |
| 20,000 | 1 of 2 | | | |
| 23,000 | 1 of 1 | 2 of 2 | 2 of 2 | |
| 26,000 | | 1 of 1 | 1 of 1 | |
| 29,000 | | 2 of 3 | 2 of 2 | 2 of 2 |
| 32,000 | | 2 of 2 | | 1 of 1 |

- These runs don't show how many users any of the servers can take. At 32,000 the
  virtual machine had only 1 to 3 GB of memory left, so nothing larger was tried.
- Hirsel failed about 0.5% of requests in both runs at 32,000. A short stall let connections reach
  the limit of 4,000, and the server refused more until it caught up.
- During the failed run at 29,000, the hypervisor took 11% of the generator's CPU time, against 1%
  in the two that passed. That may not be the cause: the pinned release passed at 17,000 with 17%.
- The pinned release failed 1.9% of requests in its failed run, and p99 was 3.7 s.

### Keeping connections open

With `MAX_CONNECTIONS=60000` and `IDLE_TIMEOUT_MS=75000`, the main-branch build passed 26,000 users
twice and used about 20% less CPU per request. It used 1.8 GB of its 2 GB, and a shorter run with
29,000 users ended when Linux killed it for exceeding 2 GB.

A higher limit alone did not help. With `MAX_CONNECTIONS=20000` and the default idle time, one run at
32,000 users failed: connections reached 20,000 during a stall, and p99 was 6.8 s. The lower limit
refuses some clients and recovers sooner. With 20,000 connections and an idle time of 75 seconds,
38% of requests failed at 30,000 users, because the open connections were all taken. So the
defaults stay at 4,000 connections and 250 ms.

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
two thread switches there.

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
