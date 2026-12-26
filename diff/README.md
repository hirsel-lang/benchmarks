# Compare edited files

Generate a three-line-context unified patch for 50,000 lines with deterministic edits, insertions and deletions. Require exit 1 and the exact GNU diff patch, including fixed labels.

Run from this directory on x86-64 Linux. Install `diff` on `PATH`.
The [shared build](../cli/compare.mk) uses [hdiff](https://github.com/hirsel-lang/htools/tree/main/tools/hdiff)
and downloads [bdiff 0.2.3](https://anoma.ly/release/bdiff/cli/stable.json) with a pinned SHA-256.

```sh
make measure
make measure CPU=2 FILTER=unified50k
```

See the [case manifest](cases.json) for arguments and expected hashes and
the [suite guide](../cli-suite/) for setup, local binaries and timing rules.
