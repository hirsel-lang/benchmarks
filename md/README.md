# Render CommonMark

Render 10,000 Markdown sections containing links, emphasis, lists and indented code blocks. Compare the HTML byte for byte with cmark.

Run from this directory on x86-64 Linux. Install `cmark` on `PATH`.
The [shared build](../cli/compare.mk) uses [hmd](https://github.com/hirsel-lang/htools/tree/main/tools/hmd)
and includes `bmd` when installed.

```sh
make measure
make measure CPU=2 FILTER=commonmark
```

See the [case manifest](cases.json) for arguments and expected hashes and
the [suite guide](../cli-suite/) for setup, local binaries and timing rules.
