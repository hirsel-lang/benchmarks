# Filter paths

Search 500,000 paths on stdin for the fuzzy query `pkg123`. Verify the complete sorted set of lines with duplicates preserved. This compares membership independently of ranking.

Run from this directory on x86-64 Linux. Install `fzf` on `PATH`.
The [shared build](../cli/compare.mk) uses [hfzf](https://github.com/hirsel-lang/htools/tree/main/tools/hfzf)
and includes `bfzf` when installed.

```sh
make measure
make measure CPU=2 FILTER=paths
```

See the [case manifest](cases.json) for arguments and expected hashes and
the [suite guide](../cli-suite/) for setup, local binaries and timing rules.
