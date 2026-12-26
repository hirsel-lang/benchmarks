# Measure a directory tree

Compare apparent bytes, allocated KiB and sorted per-directory byte totals. The allocation case expects 4 KiB blocks and one block per file and directory. Different filesystems can fail this check.

Run from this directory on x86-64 Linux. Install `du` on `PATH`.
The [shared build](../cli/compare.mk) uses [hdu](https://github.com/hirsel-lang/htools/tree/main/tools/hdu)
and downloads [bdu 0.1.3](https://anoma.ly/release/bdu/cli/stable.json) with a pinned SHA-256.

```sh
make measure
make measure CPU=2 FILTER=tree_sb_1t
```

See the [case manifest](cases.json) for arguments and expected hashes and
the [suite guide](../cli-suite/) for setup, local binaries and timing rules.
