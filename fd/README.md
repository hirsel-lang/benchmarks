# Find files

Walk 10,000 files, selecting log files by extension and paths containing `file_07`. The hash covers every output line in sorted order. `fdfind` also works.

Run from this directory on x86-64 Linux. Install `fd` on `PATH`.
The [shared build](../cli/compare.mk) uses [hfd](https://github.com/hirsel-lang/htools/tree/main/tools/hfd)
and downloads [bfd 0.1.5](https://anoma.ly/release/bfd/cli/stable.json) with a pinned SHA-256.

```sh
make measure
make measure CPU=2 FILTER=tree_ext
```

See the [case manifest](cases.json) for arguments and expected hashes and
the [suite guide](../cli-suite/) for setup, local binaries and timing rules.
