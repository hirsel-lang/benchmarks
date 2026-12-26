# Aggregate table columns

Sum the third TSV field and count server errors in the CSV, skipping the header. The TSV sum uses fixed decimal formatting to avoid exponential notation.

Run from this directory on x86-64 Linux. Install `mawk`, `gawk` on `PATH`.
The [shared build](../cli/compare.mk) uses [hawk](https://github.com/hirsel-lang/htools/tree/main/tools/hawk)
and downloads [bawk 0.1.3](https://anoma.ly/release/bawk/cli/stable.json) with a pinned SHA-256.

```sh
make measure
make measure CPU=2 FILTER=tsv_sum
```

See the [case manifest](cases.json) for arguments and expected hashes and
the [suite guide](../cli-suite/) for setup, local binaries and timing rules.
