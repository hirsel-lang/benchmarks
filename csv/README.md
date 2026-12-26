# Project CSV columns

Select `id,region` by header name from 500,000 rows. The expected output includes the header and preserves row order.

Run from this directory on x86-64 Linux. Install `xsv`, `qsv` on `PATH`.
The [shared build](../cli/compare.mk) uses [hcsv](https://github.com/hirsel-lang/htools/tree/main/tools/hcsv)
and downloads [bcsv 0.1.3](https://anoma.ly/release/bcsv/cli/stable.json) with a pinned SHA-256.

```sh
make measure
make measure CPU=2 FILTER=select
```

See the [case manifest](cases.json) for arguments and expected hashes and
the [suite guide](../cli-suite/) for setup, local binaries and timing rules.
