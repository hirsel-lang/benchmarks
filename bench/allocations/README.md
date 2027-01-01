# Allocations of warmed operations

Each row counts what one more operation allocates once everything is warm. `row.sh` captures every
allocation of two runs that differ only in how many operations they do, and subtracts. The counts do
not depend on the machine's speed. Both captures must record allocations and lose no events.
A warmed Store read can allocate zero bytes, so equal totals are valid for that row.
The `perf` counters cover both profiled runs and the work of reading the captures.

| Row | One operation |
| --- | --- |
| `grid-pointer` | A frame of the UI's 576-control grid where only the pointer moved, over 128 frames |
| `grid-one-edit` | A frame of the same grid where one control changed, over 4 frames |
| `store-get` | A point read on an open snapshot of an in-memory Store, over 32 reads |
| `http-request` | A 12-byte `std.http` reply on an open connection, client included, over 32 requests |

The HTTP client allocates nothing once warm. `grid_edits/` drives `examples/control_grid` from
<https://github.com/hirsel-lang/ui> at the commit `workload.json` pins. The setup fetches it, so it
needs GitHub.
