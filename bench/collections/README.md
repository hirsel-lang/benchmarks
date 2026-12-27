# Collections

These programs import `hirsel.ai/collections` from the Git commit in each `hirsel.hdata`, which setup
fetches, and run the traces of a C program. A row fails unless both print the same operation
count, checksum and, where there is one, verification digest.

| Rows | Hirsel | C |
| --- | --- | --- |
| `heap-*`, `dlist-*`, `radix-*` | `hirsel/heap`, `hirsel/dlist`, `hirsel/radix`: the drivers of [`data-structures`](../../data-structures/) over the package | `solutions/gemini-4-neon_high/c` there, with its C driver |
| `traces-ring_*`, `traces-lru_*`, `traces-intern_*`, `traces-bitset_*` | `hirsel/traces` | `peer.c` |
| `traces-hold_*` | A full heap, list or trie; peak memory only | The same C solutions |

`lru_cache` mixes hits with misses and `lru_evict` replaces an entry on every step. Their peak memory
shows whether slots are reused.

The list driver names nodes by the package's handles instead of by index, and does the same operations.

The trie has no rows for `prefix_count`, `autocomplete` and `mixed`: the package has no operation that
counts or limits a scan, and the adapter answers them from `prefix_scan` for checking only. `scan` is
left out too, because the package returns owned keys and the C trie returns values.
