# Hash files

Hash the log and a seven-file batch with SHA-256. A separate BLAKE3 case uses one b3sum thread. Each reference only runs its own algorithm.

Run from this directory on x86-64 Linux. Install `sha256sum`, `b3sum` on `PATH`.
The [shared build](../cli/compare.mk) uses [hhash](https://github.com/hirsel-lang/htools/tree/main/tools/hhash)
and includes `bhash` when installed.

```sh
make measure
make measure CPU=2 FILTER=sha256_log50m
```

See the [case manifest](cases.json) for arguments and expected hashes and
the [suite guide](../cli-suite/) for setup, local binaries and timing rules.
