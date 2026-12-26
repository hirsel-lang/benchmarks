# Search files and streams

Compare [hgrep](https://github.com/hirsel-lang/hgrep/tree/2e824f11b5efa4c7e5a8f3a300b4302d0ef8e0c7),
[bgrep 0.1.9](https://anoma.ly/release/bgrep/cli/stable.json) and
[ripgrep 15.1.0](https://github.com/BurntSushi/ripgrep/releases/tag/15.1.0)
on one logical CPU. Run from this directory on x86-64 Linux with Hirsel, GNU
Make, Git, curl, tar, Python 3, awk, taskset, findutils and coreutils.

```sh
make measure
make measure CPU=2 FILTER=literal-sparse
make measure CPU=2 FILTER=@suite
make measure HGREP=/path/to/hgrep/checkout BGREP=/path/to/bgrep
```

Set `HIRSEL` to an absolute compiler path to choose a kit. The [Makefile](Makefile)
pins the hgrep source revision and SHA-256 of both Linux x64 distributions
and the SQLite archive. By default [the build](../cli/compare.mk) checks the
downloads, builds hgrep in release mode, and hashes every input. An explicit
`BGREP` binary replaces the pinned download.

## Workloads

The [generator](fixtures/main.hirsel) writes 262,144 access log records
(23.6 MB), a tree with 512 source files in 32 packages, and edge cases.
The [manifest](cases.json) includes dense, sparse and missing literals,
regexes, case folding, word boundaries, inverted matches, counts and line
numbers. Three searches pipe the same log through stdin. Two search the
9.3 MB SQLite 3.50.4 amalgamation. Recursive searches exercise hidden files,
`.gitignore`, `.ignore` and positive glob selection. Other cases cover a
1 MiB line, unterminated input, UTF-8 and NUL bytes with and without `-a`.

The [shared corpus](../cli-suite/) adds a 500,000-line log count and regex
search plus two recursive counts over 10,000 files. One requests one worker
and the other lets the engine choose its worker count. Both stay on the
selected CPU. Use `FILTER=@suite` for just these four cases.

## Scoring

The [driver](../cli/main.hirsel) verifies every invocation against fixed
stdout hashes from ripgrep and the expected status. No match requires
exit 1 and empty stdout. The two invalid regexes require exit 2, empty
stdout and a diagnostic. They run once and receive no timing. Other cases
require silent stderr. Only the five `sorted` searches can reorder output.
Each emits one line per matching file, so sorting complete lines preserves
the path, content, duplicates and final newline.

Round zero checks each engine. Three timed rounds follow for each valid
cell, rotating the order between rounds and cases. Wall time includes
startup, input transfer, output capture and exit. Fixture generation,
loading the stdin source into the driver, sorting and hashing are outside
the timed interval. Each invocation has a 120-second deadline, 128 MiB of
stdout and 1 MiB of stderr. An incomplete pipe, unexpected exit, timeout,
truncation or mismatch invalidates that cell. The suite continues and exits
nonzero if any case failed.

Read `target/run.*/summary.tsv` for medians in nanoseconds and failures.
Each directory also holds raw `results.tsv`, CPU, versions, hgrep revision,
and binary and manifest hashes. Compare only complete medians on the same
case. The short edge cases are dominated by startup.
