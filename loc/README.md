# Count source lines

Count 192 Rust, JavaScript and Python files. Verify sorted lines of the tokei 13 text report, including totals and separators.

Run from this directory on x86-64 Linux. Install `tokei` on `PATH`.
The [shared build](../cli/compare.mk) uses [hloc](https://github.com/hirsel-lang/htools/tree/main/tools/hloc)
and includes `bloc` when installed.

```sh
make measure
make measure CPU=2 FILTER=sources
```

See the [case manifest](cases.json) for arguments and expected hashes and
the [suite guide](../cli-suite/) for setup, local binaries and timing rules.
