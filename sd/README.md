# Replace log text

Pipe the entire log through a global `ERROR` to `FATAL` replacement. Stdin keeps the source file unchanged.

Run from this directory on x86-64 Linux. Install `sd` on `PATH`.
The [shared build](../cli/compare.mk) uses [hsd](https://github.com/hirsel-lang/htools/tree/main/tools/hsd)
and includes `bsd` when installed.

```sh
make measure
make measure CPU=2 FILTER=log_replace
```

See the [case manifest](cases.json) for arguments and expected hashes and
the [suite guide](../cli-suite/) for setup, local binaries and timing rules.
