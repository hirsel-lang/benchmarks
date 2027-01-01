# CRDT replay

The Hirsel `crdt` package and Loro 1.19.1 replay the same recorded single-author editing sessions
from [editing-traces](https://github.com/josephg/editing-traces). A row fails unless each engine ends
with the text the recording ends with.

| Trace | Edits | Final Unicode scalars |
| --- | ---: | ---: |
| `automerge-paper` | 259,778 | 104,852 |
| `seph-blog1` | 137,993 | 56,769 |
| `rustcode` | 40,173 | 65,218 |

| Row | Timed |
| --- | --- |
| `TRACE-edit` | Typing the session into one document |
| `TRACE-merge` | Applying the recorded operations to a second, empty document |

Each sample runs on the CPU selected by the runner. Reading the trace, making the operations
for `merge`, encoding and checking the text are outside `replay_ns`. The `perf` counters and
`peak_rss` cover the whole process.

The following differences affect comparisons.

- Loro commits once per recorded transaction. Hirsel has no transactions and records each edit.
- In `merge`, Loro decodes and imports one encoded update per transaction. Hirsel applies operations
  already in memory, one at a time, so its time has no decoding.
- `encoded_bytes` is Loro's snapshot, which holds its history, and Hirsel's uncompressed
  `crdt.save` output for the whole text state. The formats differ.

`setup.sh` fetches the pinned package, the traces (checked against the package's SHA-256 list) and
Loro's crates, so preparing needs Git, Python 3, Cargo and the network. Timing needs none of them.
