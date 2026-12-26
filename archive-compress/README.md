# Tar and compression

Run `make -C archive-compress measure CPU=38 ROUNDS=3` on Linux with Bash 5,
GNU tar, zstd, gzip, diffutils, taskset and Hirsel on PATH. Choose an allowed
logical CPU. Set `HIRSEL` to select another compiler. The release CLI uses the
pinned [archive](https://github.com/hirsel-lang/archive/tree/67076bf2be837065f52d4373df00991ec9b73224)
reader and writer, `std.zstd` and `std.flate`.

The fixture has 100 directories of 100 nonempty regular files. Each record
mixes English text, JSON, generated source, repeated log lines and 128 bytes
from a seeded linear congruential generator. Concatenating the records in
generation order gives a synthetic 5,046,304-byte corpus. This is a
Silesia-style mix, with no files taken from Silesia.

Both writers emit sorted USTAR with epoch timestamps, numeric owner and group
zero, 0755 directories, 0644 files and 10 KiB records. The CLI buffers the
small members in memory and expects one data chunk per file. It targets this
fixture only. Each round compares the archives byte for byte, extracts each
with the other reader and recursively compares both trees with the source.
Both decoders are timed on the same C-produced frames. The harness also
decodes the Hirsel frames with both readers and compares all outputs with the
original. Encoded sizes may differ.

| SHA-256 input | Digest |
|---|---|
| Corpus | `053e6c2442e638506058b906be12766a8fb5fa15c789585919f917bafdb89926` |
| Both tar files | `33f8517545dd994dfe7ca24c8e88d68c6e887ba50f1bcc40090c8953fde85309` |

## Measured run

Three interleaved pairs on an AMD EPYC 7401P, CPU 38, ext4, Linux x86-64,
Hirsel 82051f35c5, GNU tar 1.35, zstd 1.5.7 and gzip 1.14. Median wall
milliseconds include startup and file I/O. Fixture generation and verification
are outside the timer. Files use the normal page cache without fsync.

| Operation | Hirsel ms | Peer ms | Hirsel bytes | Peer bytes |
|---|---:|---:|---:|---:|
| Tar create | 97.774 | 111.512 | 10,301,440 | 10,301,440 |
| Tar extract | 343.255 | 359.963 | | |
| Zstd level 3 | 31.021 | 32.985 | 1,471,237 | 1,494,456 |
| Zstd decode | 10.901 | 11.954 | | |
| Gzip level 6 | 50.136 | 76.630 | 1,548,012 | 1,558,635 |
| Gzip decode | 20.763 | 14.651 | | |

In separate `strace -f -c` runs, walking and calling `std.dir.stat` before
opening every file cost 20,104 openat2 calls and as many closes. Calling
`std.file.stat` on the handle used to read each file brought both counts to
10,104. Creation still issued 10,002 fstat calls and 202 getdents64 calls.
Extraction issued 10,003 openat2 calls, 10,000 writes and 100 mkdirat calls.
The two codec runs for zstd used ten reads to encode and eight to decode,
with one output write each. Neither showed a zstd slowdown on this corpus.
Gzip decode took 42% longer than GNU gzip. The measurements do not isolate
the cause inside the decoder.
