# Print a source file

Pipe a Rust module containing 2,048 functions through plain mode with paging and color disabled. The output must match every source byte, including the final newline. `batcat` also works.

Run from this directory on x86-64 Linux. Install `bat` on `PATH`.
The [shared build](../cli/compare.mk) uses [hbat](https://github.com/hirsel-lang/htools/tree/main/tools/hbat)
and includes `bbat` when installed.

```sh
make measure
make measure CPU=2 FILTER=plain
```

See the [case manifest](cases.json) for arguments and expected hashes and
the [suite guide](../cli-suite/) for setup, local binaries and timing rules.
