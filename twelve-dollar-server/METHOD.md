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

## What the pinned Hirsel release adds

Every figure includes these costs and limits of the release in [pins.json](pins.json):

- A C call that may wait goes through a helper thread when the program has other tasks. Every
  SQLite call here is declared as one that may wait, because it can read the disk, so each one
  pays for two thread switches.
- The scheduler's work to queue a task grows with the number of open connections.
- To accept a connection, `std.http` looks at every slot, and there are `MAX_CONNECTIONS` of them.
- The kernel's work to map memory grows with the number of open connections, because each one's
  stack leaves a gap that Linux tries and refuses. With 10,000 idle connections the server spent
  most of its CPU there and requests failed.
- A Hirsel program may open TCP sockets with 2 GiB of kernel buffers in all, and each socket counts
  with the kernel's default size even when it uses less. With Linux's usual defaults, a process
  that holds 14,562 connections closes every further one at once.

The second, third and fourth make idle connections expensive, so the defaults close them after
250 ms. Hirsel's main branch has fixed those three.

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
