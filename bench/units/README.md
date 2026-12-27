# Units session, tool server and load generator

`session_u.hirsel` serves the A1 agent session with one owner per connection.
`toolsrv` holds each tool call for 1 ms and `loadgen` offers turns independently of
replies. The original Tokio peer is frozen at the inputs below, in the history of
`https://github.com/hirsel-lang/hirsel.git`. No driver pairs the two arms and
`hirsel-perf` records no rows for them.

An A1 pass requires intended-arrival p99 at most 5 ms, an independently correct reply
for every issued turn, zero timeouts and clean exits. The clock includes the 1 ms tool
holds and any queueing on a connection. The eight committers each wait 400 µs after
their first record, drain up to 4,096 records and call `fdatasync` once before
acknowledging the batch.

## Single-stream echo floor

The [floor cell](floor/README.md) compares one dedicated Cores Unit with
single-threaded epoll and io_uring references on a synthetic 64-byte TCP stream.
It has its own pinned Poisson generator, load calibration and separate clock
diagnostics. Its latency percentiles describe this stream only.

## Frozen A1 inputs

| Source | Git blob | SHA-256 |
| --- | --- | --- |
| `bench/units/rust/src/bin/loadgen.rs` | `82e286b669b566407d2dd28fffa8a9d31bec92e2` | `b08600e0931b7b0eec6cff3d161c94f22a5f88df0d000cbf2311216f43211063` |
| `bench/units/rust/src/bin/toolsrv.rs` | `d909c5c36a9329f6643379648be52d628c76f098` | `73ba2993e3ff143401a6d52ca8bf5eb330404de126baae2605a15385ae8d4cd2` |
| `bench/units/rust/src/bin/twin.rs` | `122df63da219a5a8421abe13fe675c4ab97c8a27` | `c39f9913bd7d89a04bde2d73f25320349e49cf892df55d765f0fcb0113ddef35` |
| `bench/units/rust/src/lib.rs` | `f130291aea4d2600ad9f82723906b2ac2144e0db` | `8632eebc72a7dffdb5354a3836f4c6fb8c5d7364c471054b8531b4f1ef5acfa3` |
| `bench/units/rust/Cargo.toml` | `aaeb0a7ee1e2b3d5731ec532cc98dbc017b5c981` | `faf31e580c879f6c5491e033d59c54951d1938038d78950b080a597eed000d8b` |
| `bench/units/rust/Cargo.lock` | `75604cca7859c3cc5d99d9ca73910afe7e957d17` | `1c9e003b82fdb03a7748fda4130408910b032971f613f431496b7daedd5259ee` |
| `bench/units/rust/rust-toolchain.toml` | `2b03d5c1b935128c84b541afbc62df45e52ffc2e` | `da74f15d4ea22066934e0bfe22c80c56f370325f9cbec579de66f080046cca1c` |
