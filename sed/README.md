# Edit log streams

Substitute severity names, delete debug lines, select errors and combine an extended regex capture, a line range and a deletion. Every output byte counts.

Run from this directory on x86-64 Linux. Install `sed` on `PATH`.
The [shared build](../cli/compare.mk) uses [hsed](https://github.com/hirsel-lang/htools/tree/main/tools/hsed)
and includes `bsed` when installed.

```sh
make measure
make measure CPU=2 FILTER=log_sub
```

See the [case manifest](cases.json) for arguments and expected hashes and
the [suite guide](../cli-suite/) for setup, local binaries and timing rules.
