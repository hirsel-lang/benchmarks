# Count lines, characters and words

Count lines and characters in the 500,000-line log and words in the tab-separated region rows. Each result includes the input path.

Run from this directory on x86-64 Linux. Install `wc` on `PATH`.
The [shared build](../cli/compare.mk) uses [hwc](https://github.com/hirsel-lang/htools/tree/main/tools/hwc)
and includes `bwc` when installed.

```sh
make measure
make measure CPU=2 FILTER=log_lines
```

See the [case manifest](cases.json) for arguments and expected hashes and
the [suite guide](../cli-suite/) for setup, local binaries and timing rules.
