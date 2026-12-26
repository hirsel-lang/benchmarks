# CLI comparison

Run all 18 suites from the repository root on x86-64 Linux.

```sh
make -C cli-suite measure CPU=2
make -C cli-corpus verify
make -C grep measure FILTER=@suite CPU=2
make -C jq measure FILTER=events-select CPU=2
```

Choose one allowed CPU or omit `CPU` to use the first. Install Hirsel, GNU Make,
Git, curl, tar, awk, taskset, findutils and GNU coreutils. Set `HIRSEL` to an
absolute compiler path to select a kit. Install the original tools you want
to compare on `PATH`. The grep and jq builds supply rg, jq and kjq.
On systems with prefixed GNU coreutils the build prefers `gnuwc`,
`gnusort`, `gnudu` and `gnusha256sum`.

| Suite | Hirsel | Peer | Originals |
|---|---|---|---|
| [wc](../wc/) | `hwc` | `bwc` | `wc` |
| [sort](../sort/) | `hsort` | `bsort` | `sort` |
| [fd](../fd/) | `hfd` | `bfd` | `fd` |
| [sd](../sd/) | `hsd` | `bsd` | `sd` |
| [du](../du/) | `hdu` | `bdu` | `du` |
| [awk](../awk/) | `hawk` | `bawk` | `mawk`, `gawk` |
| [csv](../csv/) | `hcsv` | `bcsv` | `xsv`, `qsv` |
| [loc](../loc/) | `hloc` | `bloc` | `tokei` |
| [bat](../bat/) | `hbat` | `bbat` | `bat` |
| [hash](../hash/) | `hhash` | `bhash` | `sha256sum`, `b3sum` |
| [grep](../grep/) | `hgrep` | `bgrep` | `rg` |
| [sed](../sed/) | `hsed` | `bsed` | `sed` |
| [fzf](../fzf/) | `hfzf` | `bfzf` | `fzf` |
| [jq](../jq/) | `hjq` | `bjq` | `jq`, `kjq`, `jaq` |
| [diff](../diff/) | `hdiff` | `bdiff` | `diff` |
| [toml](../toml/) | `htoml` | `btoml` | `yq` |
| [md](../md/) | `hmd` | `bmd` | `cmark` |
| [ps](../ps/) | `hps` | `bpm` | `ps` |

The fd, du and loc Makefiles pin the compiler approval for read-only
filesystem traversal and working-directory discovery. The ps build pins
read-only access to `/proc`.

The [shared build](../cli/compare.mk) pins htools. Each suite with a published
peer pins the x86-64 archive and checksum in its Makefile. For other peers
put a local build on `PATH`. Missing optional tools
have no score. A suite with no engines reports an error.

Use `HTOOLS=/absolute/checkout` for local edits. For one htools suite,
`HIRSEL_BIN=/path/to/binary` or `PEER_BIN=/path/to/binary` selects a prebuilt
executable. The grep and jq suites also accept their own source and peer
overrides. Set `FTL_BIN=/absolute/directory` to include matching `ftl*`
executables in the raw results. These use the default arguments in each
manifest and never compete for the fastest original column.

## Fixtures

The [Hirsel generator](../cli-corpus/main.hirsel) recreates the
`cli-suite-corpus-v3` streams, the 100 × 100 file tree and extra TOML,
Markdown, source and fuzzy-search fixtures. By default the tree uses
`.hdata` for the 20% source-file group. To reproduce the original v3 paths,
pass `TREE_EXT` with the upstream source extension without a leading dot.
Both layouts have separate pinned SHA-256 manifests. The verifier hashes
every relative path and file digest in byte order. Suites hard-link their
inputs on the same filesystem.

## Reading results

The aggregate runs each suite sequentially. For grep and jq it selects
only the four searches and three event queries marked `shared`. Running
`make measure` inside either directory still selects its full manifest.
Each run creates a fresh `target/run.*/comparison.md` and per-tool TSVs.
Per-suite run directories also record raw samples, binary and input hashes,
versions, revision and CPU.

The [runner](../cli/main.hirsel) checks one warmup and three timed executions
per engine, rotating order. Median wall time includes launch, I/O and exit.
The 120-second deadline, exit status, complete pipes and SHA-256 checks
apply to every invocation. Verification happens outside the timer. Sorted
cases require complete UTF-8 lines and preserve duplicates. The live process
case checks the stable PID 1 relationship. Failed cells receive no timing.
The [report](main.hirsel) picks the lowest verified original median per
case and preserves missing and failed results. A failed comparison exits
nonzero after the other suites finish.
