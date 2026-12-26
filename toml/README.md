# Read a TOML key

Read `service9999.port` from 10,000 tables. The reference is Mike Farah’s yq v4 with TOML input and YAML scalar output.

Run from this directory on x86-64 Linux. Install `yq` on `PATH`.
The [shared build](../cli/compare.mk) uses [htoml](https://github.com/hirsel-lang/htools/tree/main/tools/htoml)
and downloads [btoml 0.2.0](https://anoma.ly/release/btoml/cli/stable.json) with a pinned SHA-256.

```sh
make measure
make measure CPU=2 FILTER=lookup
```

See the [case manifest](cases.json) for arguments and expected hashes and
the [suite guide](../cli-suite/) for setup, local binaries and timing rules.
