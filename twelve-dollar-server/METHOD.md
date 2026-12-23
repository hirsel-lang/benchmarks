# Method

`make bench` runs the challenge's unmodified `bench/load.js` once against a fresh copy of its
database and writes `receipt.json`, `k6.json` and `server.json` to `RESULT`.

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

A shorter run is a probe and never qualifies.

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
- The program can wait on at most 4,096 sockets. The server refuses connections above 4,000.
- The scheduler's work to queue a task grows with the number of open connections.

## Metrics

| Name | Meaning |
|---|---|
| `users` | Simulated users during the hold |
| `requests`, `request_rate` | All requests, and their average rate including the ramps |
| `latency_p95`, `latency_p99`, `latency_max` | `http_req_duration` from k6, for the whole run |
| `failed_ratio` | Share of requests k6 counted as failed |
| `server_cpu_per_request` | The server's CPU time, startup and connection handling included, divided by requests |
| `server_memory_peak` | Peak memory of the server's control group, page cache included |
| `host_load1_before` | The machine's 1-minute load average before the run |
