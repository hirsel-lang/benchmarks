# Structures

Five data structures, each written natively in Hirsel and as a matched
safe-Rust twin, driven through the same operations:

| Structure | Design | Cases | Full size |
|---|---|---|---|
| `hashmap` | open addressing, linear probing, multiplicative hash, max load 7/8, backward-shift delete | `get_hit` `get_miss` `insert` `mixed` `churn` | 2,000,000 |
| `heap` | array binary min-heap, hole sifts, Floyd build | `hold` `replace` `push_random` `pop_all` `merge` | 3,000,000 |
| `unionfind` | one i32 array (root holds -size), union by size, path halving | `find_deep` `random_unions` `percolation` `kruskal_small` `mixed_small` | 4,000,000 |
| `btree` | CLRS B-tree, minimum degree 16, inline entries, arena nodes with a free list | `get_hit` `insert_random` `range_short` `delete_random` `mixed` | 4,000,000 |
| `radix` | path-compressed byte trie, sorted child arrays, subtree counts, arena with free list | `insert` `get_hit` `get_miss` `longest_prefix` `prefix_count` `autocomplete` `scan` `remove` `mixed` `churn` | 1,500,000 |

The specifications and the workload generators (key streams, operation mixes,
checksum and verify folds) follow the demodin-eval upstream prompts and driver;
both programs reimplement them, nothing is vendored, and neither uses FFI,
`unsafe`, SIMD or prefetch hints.

- `hirsel/`: `support` (driver helpers and the gate), one module per structure
  with its cases, `main` dispatching `<structure> <case> <n> <gate>`.
- The Rust twin is a frozen offline control at `1163d25ed7fd1151459fc48aa21dac0392a6eb7f`
  (pinned by SHA-256 in `bench/perf-canary/BUCK`).
- [`data-structures/`](../../data-structures/) measures these five structures and four more against
  C, C++, Rust, Zig and Go. Its results are the recorded ones.

## Correctness

Each case returns `RESULT <ops> <checksum> <verify>`: the checksum folds every
operation's result and `verify` walks the final structure (full scan, sampled
lookups, edge keys, structure-specific probes). `check` runs every case at
n = 1, 17 and 100000 and requires Hirsel and Rust to agree. Radix also compares
both arms to signatures generated independently by the upstream C reference.
Use `check --only radix` to run just these cases.

Radix accepts keys of 0–255 bytes, including embedded zeroes. The cases exercise
shared-prefix misses, prefixes ending inside compressed labels, listing in
unsigned byte order, subtree counts after splits and merges, and caller-owned
buffers. Autocomplete returns at most eight values. Churn seeds at most 16,384
keys and draws operations from a pool of at most 32,768 keys.
