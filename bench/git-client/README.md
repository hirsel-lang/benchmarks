# Git client

The Hirsel Git client from <https://github.com/hirsel-lang/git> and stock Git 2.53 do the same work
on the same repositories. A row fails unless both give the same answer. `workload.json` pins the
client's commit, and `setup` builds it with that repository's `make install` and
`make verification`.

| Row | One sample |
| --- | --- |
| `cat-file` | 200 processes that each print one file from a pack of 413,002 objects |
| `batch-check` | The type and size of all 413,002 objects |
| `diff` | One patch across 2,000 commits |
| `diff-each` | 100 processes that each print one commit's patch, as `log -p` would |
| `fetch` | 10,211 commits, 45,002 objects, from a local directory into an empty repository |
| `index-pack-large` | A 210 MiB pack from stdin, checked, indexed and written |
| `receive-large` | The same pack as a fetch reply |

`receive-large` uses the client repository's fixture, which reads the reply `upload-pack` sent.
Git reads the bare pack with `index-pack`, and also writes an index, so the row favours Hirsel by
that write.

`corpus/` writes the same `fast-import` stream on every machine. Every process runs on processors 2
and 4. Git packs with one thread.

The client has no `log -p`, and refuses to serve a local fetch above 128 MiB, so `fetch` takes only
the first tenth of the history.

The setup needs GitHub for the pinned client. It takes about a minute and 2 GiB of disk.
