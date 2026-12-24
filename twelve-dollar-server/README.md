# Twelve-dollar server

A [Hirsel](https://github.com/hirsel-lang/hirsel) server for the
[$12 server challenge](https://github.com/arjaythedev/twelve-dollar-server-challenge): a small
feed API over a 250 MB SQLite database, load-tested on a box with one virtual CPU and 2 GB of
memory.

**Status: local only.** This server has not been submitted to the challenge or run on its
benchmark machine. The pinned test suite passes 42 of 42 checks.

## Run it

You need x86-64 Linux, `clang`, `lld`, `llvm`, `curl`, `git`, `jq`, `make`, `openssl`,
`sqlite3`, `unzip` and Node.js 18 or later.

```sh
make check
```

This downloads the versions in [pins.json](pins.json), compiles SQLite and the server, creates
the challenge's database and runs its unmodified `test/run.sh`. Everything goes under `target/`.
Set `LLVM_PREFIX` if LLVM is outside `/usr`, for example `LLVM_PREFIX=/usr/lib/llvm-21`, and
`PORT` if 3000 is in use. `make server` builds `target/server` alone.

`make bench` runs the challenge's load test on your machine, and `make routes` measures each
route's CPU time. [METHOD.md](METHOD.md) explains the settings and the receipt.

## Local results

One run each of the challenge's load test, with a 60-second ramp and a 5-minute hold. The server
had one CPU and 2 GB of an 8-CPU AMD EPYC virtual machine, and the load generator ran on six of
its other CPUs.

| Users | Requests/s | Failed | p95 | p99 | Memory | Receipt |
|---|---|---|---|---|---|---|
| 10,000 | 934 | 0 | 6.9 ms | 25.5 ms | 79 MB | [users-10000](results/epyc-vm/users-10000/receipt.json) |
| 14,000 | 1,307 | 0 | 5.6 ms | 25.8 ms | 101 MB | [users-14000](results/epyc-vm/users-14000/receipt.json) |

The server ran out of CPU in two shorter runs with 20,000 users on this machine, and 12% and 25%
of requests failed. These figures can't be compared with the challenge's scores:
[METHOD.md](METHOD.md#differences-from-the-challenges-machine) lists the differences.

## How it works

- [app/main.hirsel](app/main.hirsel) serves HTTP/1.1 with `std.http` and has the five routes.
- [app/token.hirsel](app/token.hirsel) checks the signature, algorithm, expiry and claims of the
  token on every authenticated request.
- [app/database.hirsel](app/database.hirsel) runs SQLite in the server's process. One task owns
  the connection and its prepared statements. Every read runs its own query. Waiting writes share
  a transaction, and each reply waits for the commit. The database uses WAL with
  `synchronous=NORMAL`.

The server caches no responses, rows or token checks. The SQLite source is unpatched 3.54.1,
used through [hirsel-lang/sqlite](https://github.com/hirsel-lang/sqlite). `make` compiles it
instead of using that package's compiled archive.

The server closes a connection after 250 ms without a request. The challenge's users pause for at
least three seconds between requests, so a longer limit only keeps idle connections open. It
accepts 4,000 connections at a time and answers more with 503, because the pinned Hirsel release
can wait on at most 4,096 sockets.

The challenge's signing key is 23 bytes, shorter than `std.jwt` accepts for HS256, so this
server checks tokens itself with the standard library's HMAC.

## Attribution

The API, test suite, database generator and load test are by the
[$12 server challenge](https://github.com/arjaythedev/twelve-dollar-server-challenge) authors.
They are downloaded at the pinned commit, not copied here.
