# Git client

The Hirsel Git client from <https://github.com/hirsel-lang/git> and stock Git 2.53 do the same work
on the same repositories. A row fails unless both give the same answer. `workload.json` pins the
client and the last SSH revision with its `ssh.client.Command` API. The setup removes the
obsolete `waits` annotations from SSH, binds that package in the client's workspace and gives
the task input tuple in `cli/stopping.hirsel` its declared worker type. It then runs `make install`
and builds the client's `perf` fixture in release mode. Every measured fetch is local.

| Row | One sample |
| --- | --- |
| `cat-file` | 200 processes that each print one file from a pack of 413,002 objects |
| `batch-check` | The type and size of all 413,002 objects |
| `diff` | One patch across 2,000 commits |
| `diff-each` | 100 processes that each print one commit's patch, as `log -p` would |
| `fetch` | 10,211 commits, 45,002 objects, from a local directory into an empty repository |
| `index-pack-large` | A 210 MiB pack from stdin, checked, indexed and written |
| `receive-large` | The same objects as a fetch reply |

`receive-large` uses the client repository's fixture, which reads the reply `upload-pack` sent.
Git indexes the bare pack from `pack-objects --revs`. Both sides must agree on the object
count, root tree and pack checksum. Git also writes an index, so the row favours Hirsel by
that write.

`corpus/` writes the same `fast-import` stream on every machine. All processes use the CPU
selected by the runner. Git packs with one thread. The `perf` counters cover the whole sample,
including setup inside `row.sh` and answer checks after the timed command.

The client has no `log -p`, and refuses to serve a local fetch above 128 MiB, so `fetch` takes only
the first tenth of the history.

The setup needs GitHub for the pinned client and SSH package. It takes about a minute and 2 GiB of disk.
