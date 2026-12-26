# Sort records

Sort the log lexically, then run numeric, unique and reverse sorts over 500,000 signed integers. Each invocation requests one worker.

Run from this directory on x86-64 Linux. Install `sort` on `PATH`.
The [shared build](../cli/compare.mk) uses [hsort](https://github.com/hirsel-lang/htools/tree/main/tools/hsort)
and downloads [bsort 0.1.1](https://anoma.ly/release/bsort/cli/stable.json) with a pinned SHA-256.

```sh
make measure
make measure CPU=2 FILTER=lex_1t
```

See the [case manifest](cases.json) for arguments and expected hashes and
the [suite guide](../cli-suite/) for setup, local binaries and timing rules.
