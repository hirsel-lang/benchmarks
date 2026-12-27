# Zstandard decode

`std.zstd` and the machine's libzstd decompress the same level-3 frame, 4 MiB of generated text and
JSON lines. A row fails unless both produce the same bytes.

| Row | One sample |
| --- | --- |
| `text` | 64 decodes into one buffer on processor 2: time, bytes per nanosecond (GB/s) and peak memory |
| `text-instructions` | User instructions per output byte |

`text-instructions` counts a process that decodes once and one that decodes 17 times, and subtracts,
so neither the start of the process nor the digest is in the result. Where the kernel keeps counters
from ordinary users, `row.sh` runs `perf` with `sudo -n` and gives up root before the decoder starts.

libzstd's version is that of the machine, so compare results from one machine only.
