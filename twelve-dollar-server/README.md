# Twelve-dollar server

A [Hirsel](https://github.com/hirsel-lang/hirsel) server for the
[$12 server challenge](https://github.com/arjaythedev/twelve-dollar-server-challenge): a small
feed API over a 250 MB SQLite database, load-tested on a box with one virtual CPU and 2 GB of
memory.

**Status: local only.** This server has not been submitted to the challenge or run on its
benchmark machine. The pinned test suite passes 42 of 42 checks.

## Run it

You need x86-64 Linux and Hirsel 0.6.0 or later. The app is an ordinary locked package, and
Hirsel fetches its one dependency:

```sh
hirsel check app --locked
hirsel build app --release --locked -o server
```

Without an installed Hirsel, `make hirsel` downloads the pinned release to `target/hirsel/hirsel`.
That release crashes while fetching the dependency if the `hosts` line of `/etc/nsswitch.conf` names
`mdns4_minimal`, as desktop Ubuntu's does.

The server needs the challenge's database. `make database` creates one and puts a copy in
`target/data`:

```sh
make database
JWT_SECRET=twelve-dollar-challenge hirsel run app --release --locked \
  --rebind-dir data="$PWD/target/data"
```

It listens on 127.0.0.1:3000 unless `HOST` or `PORT` says otherwise. A built server opens
`feed.db` in the directory it starts in.

## Test it

These use the versions in [pins.json](pins.json) and write only to `target/`.

| Command | What it does | Also needs |
|---|---|---|
| `make check` | Runs the challenge's unmodified `test/run.sh`, 42 checks, on a fresh database | Node.js 18 or later, `sqlite3`, `openssl` |
| `make test` | Makes SQLite's ping fail and checks that `/health` answers 503 with the error, which the challenge's suite doesn't cover | nothing |
| `make sqlite` | Compiles SQLite from source and compares it with the archive the server links | `openssl`, `unzip` |
| `make routes` | Measures each route's CPU time and latency | the needs of `make check`, systemd |
| `make bench` | Runs the challenge's load test and writes a receipt | the needs of `make sqlite` and `make routes` |

All of them need `curl`, `git`, `jq` and `make`. Set `PORT` if 3000 is in use.
[METHOD.md](METHOD.md) explains the measurements.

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

The server caches no responses, rows or token checks. SQLite is unpatched 3.54.1, from
[hirsel-lang/sqlite](https://github.com/hirsel-lang/sqlite) at the commit in
[app/hirsel.lock](app/hirsel.lock). That package includes a compiled archive. `make sqlite`
compiles the same archive from SQLite's published source and fails if one byte differs.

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
