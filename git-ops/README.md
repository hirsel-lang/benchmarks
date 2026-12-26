# Packed Git repository operations

Run `make -C git-ops measure CPU=38 ROUNDS=3` with Linux, Bash 5, taskset,
Git, Hirsel and network access to fetch the client and its dependencies.
Choose an allowed logical CPU. Set `HIRSEL` to select the compiler.
The timed Hirsel implementation is the upstream pure-Hirsel
[client and library at ad59f5e](https://github.com/hirsel-lang/git/tree/ad59f5ebf3684ab279e2832c29280eb64177795f).
The Makefile builds its release executable using the upstream install target.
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

Three interleaved pairs on an AMD EPYC 7401P, CPU 38, ext4, Linux x86-64,
Hirsel 82051f35c5 and Git 2.53.0. Median wall milliseconds include startup
and output to regular files. Setup and verification are outside the timer.
No gix executable was installed.

| Command | Lines | Hirsel ms | Git ms |
|---|---:|---:|---:|
| `status --porcelain=v1` | 257 | 18.795 | 14.424 |
| `diff HEAD` | 2,304 | 24.083 | 23.994 |
| `log --format='%H %s'` | 3,072 | 45.065 | 20.827 |
| `rev-list --objects HEAD` | 15,360 | 88.973 | 51.361 |

Log throughput was 68,168 vs 147,501 commits/s. Packed traversal reached
172,637 vs 299,060 objects/s. A separate `strace -f -c` of the Hirsel object
walk recorded 1,304 pread64 calls. C Git's largest syscall count was 3,229
writes. The trace alone cannot apportion the elapsed gap between pack I/O,
decompression and traversal.
