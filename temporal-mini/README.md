# Temporal Mini

This suite implements the three-step workflow from [Koru Temporal Mini](https://github.com/korulang/koru-benchmarks/tree/67a2c9cd196c0033ef9c668aa6db018753dabb94/suites/temporal-mini), pinned to `67a2c9cd196c0033ef9c668aa6db018753dabb94`
under the [MIT license](LICENSE-koru). The benchmark follows the event and
batch contract in `seq3.k`. The two programs run independently of Koru.

## Run

Use GNU Make, Hirsel, a C17 compiler, zlib development headers, Bash, GNU
coreutils and cmp. Run `make check HIRSEL=hirsel` in this directory.
The check runs both programs in all three modes at all three sizes. It
compares every JSON field, checks that memory mode creates no file and
compares every disk WAL byte against the peer and a fixed SHA-256 digest.
The digest includes the eight-byte file header.

For a single run, use `target/hirsel fsync 10000 250` or
`target/peer fsync 10000 250` in a clean working directory. Both programs
require a new `seq3.wal` for disk modes. The portable runner executes
[seven paired rows](workload.json), including a partial final commit.
One sample includes process startup, the batch loop, any file I/O, and
the JSON summary. File checks run outside the timer.

| Workflows | Batch | Events | WAL bytes | Commits | Checksum |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 251 | 250 | 2,008 | 115,075 | 2 | 12776562938537529227 |
| 10,000 | 250 | 80,000 | 4,635,674 | 40 | 16462073416123139251 |
| 10,000 | 1,000 | 80,000 | 4,635,674 | 10 | 16462073416123139251 |

## What the rows measure

Each workflow starts with the workflow ID as its auxiliary value. Three
schedule and completion pairs follow. The second and third results depend
on the previous result's byte length. The final event repeats the third
result. Sequence numbers restart at one for every workflow.

[frame.hirsel](frame.hirsel) appends a 44-byte little-endian event header,
key, payload and IEEE CRC-32 using core integer writes and `std.crc32`.
[wal.hirsel](wal.hirsel) accepts a workflow callback, reuses a 512 KiB
batch buffer and folds the CRCs and result bytes into the checksum.
[peer.c](peer.c) uses explicit field offsets, a loop over step keys and
zlib CRC-32. Both implementations emit events directly.

- `in-mem` constructs and checksums all frames, then reuses the buffer.
- `buffered` writes `BFWAL001` separately and drains each whole batch
  to the file descriptor. The operating system may cache these writes.
- `fsync` also synchronizes the open writer before counting each commit.

Compare `instructions:u` and `cycles:u` in memory mode for formatting,
encoding and checksum costs. Compare wall time across the two batch sizes
on the same filesystem for the cost of the different sync counts.
These rows cover sequential execution and WAL generation. They make no
claim about replay, recovery or power-loss durability.
