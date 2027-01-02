# Packed Git repository operations

Run `make -C git-ops measure CPU=38 ROUNDS=3` with Linux, Bash 5, taskset,
Git, Hirsel and network access to fetch the client and its dependencies.
Choose an allowed logical CPU. Set `HIRSEL` to select the compiler.
The timed Hirsel implementation is the upstream pure-Hirsel
[client and library at 05620779](https://github.com/hirsel-lang/git/tree/05620779bb6c27b3aa89823728ebc0ae04538d7a).
The Makefile builds the pinned CLI from its lockfile. Run `make -C git-ops test`
to build both the client and the local Exec policy for the four parity tests.
That client has the normal Git client's broad host and filesystem access.

The Hirsel generator writes a deterministic Git fast-import stream. C Git
imports it into a new SHA-1 repository, checks out 3,072 files across 64
directories and repacks the full history with one thread. The expected tip is
`553fe08d5704bae80cea975abb58239b7ae3d57e`. The harness modifies 256 files,
stages four and adds one untracked path. Both clients read that same worktree,
index and pack. System and global Git configuration and optional index updates
are disabled.

Each round compares stdout byte for byte without sorting or stripping paths.
[Expected SHA-256 digests](outputs.sha256) pin all four streams. The object
walk includes history traversal, tree decoding and path formatting. It lists
blob IDs without inflating every blob. It measures packed traversal throughput.

## Measured run

Nine interleaved pairs on an Intel Core i9-13900, CPU 2, ext4, Linux x86-64,
[client 39eb6db](https://github.com/hirsel-lang/git/tree/39eb6dbbfba228e92f7f8bb08a814bd6c7aba38f),
the Hirsel compiler of release `bootstrap-3da3a31e` and Git 2.53.0. Median wall
milliseconds include startup and output to regular files. Setup and
verification are outside the timer.

| Command | Lines | Hirsel ms | Git ms |
|---|---:|---:|---:|
| `status --porcelain=v1` | 257 | 18.328 | 8.720 |
| `diff HEAD` | 2,304 | 8.840 | 9.466 |
| `log --format='%H %s'` | 3,072 | 6.350 | 8.102 |
| `rev-list --objects HEAD` | 15,360 | 15.548 | 19.698 |

Log throughput was 483,780 vs 379,166 commits/s. Packed traversal reached
987,908 vs 779,775 objects/s. Most of the `status` gap is waiting: Linux
pauses a process with several threads for milliseconds each time its table of
open files doubles, here at 64, 128, 256 and 512 descriptors.
