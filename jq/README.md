# jq filters

Compare [hjq](https://github.com/hirsel-lang/hjq/tree/6cb3e65d93ede9f3a0ab6a4bf750e938e6ddf3fa),
jq 1.8.2, kjq 0.1.1 and [bjq 0.1.2](https://anoma.ly/release/bjq/cli/stable.json) on the same core.
The [Hirsel driver](../cli/main.hirsel) checks every invocation and prints the median wall
time in nanoseconds beside any failures. A failed filter has no score.

Use x86-64 Linux, Hirsel, GNU Make, Git, curl, tar, sha256sum, gawk, taskset and Python 3.11+.
Run from this directory. The first run downloads the pinned sources and peer binaries
and generates about 210 MiB of data. Set HIRSEL to an absolute compiler path to select a kit.

```sh
make conformance
make measure FILTER=zq-tiny
make measure FILTER=@suite JAQ=/path/to/jaq
make measure
make -k conformance measure CPU=2 BJQ=/path/to/local/bjq
```

Conformance runs the [pinned jq CLI suite](https://github.com/hirsel-lang/hjq/tree/6cb3e65d93ede9f3a0ab6a4bf750e938e6ddf3fa/tests)
against each engine. Inspect all eight logs under `target/conformance.*/`.
The 879 value cases compare JSON streams and require exit 3 for rejected filters.
The 881 strict cases also check bytes, status and diagnostics and include two
shell scripts, each counted once. Each log lists every failure without waivers.
Measure runs all 38 filters by default. Select one allowed core with `CPU=2` or
point `HJQ` to a local checkout to measure an edit. The default bjq download
uses the [pinned Linux x64 archive and SHA-256](Makefile). Set `BJQ` to use
a local binary instead. Both commands return nonzero
on any discrepancy, including a reference failure. jq itself rejects the
100,000 definitions case, which should produce an empty stream. Use `make -k`
to run both commands even if one reports discrepancies.

## Method

The [cases](cases.json) freeze the argument vectors and stdin from
[Kova's generator](https://github.com/kovalang-org/kova/blob/1a0ea9365aaa/bench/build_vs_run/checks.py#L93).
They cover startup, a Brainfuck interpreter, repeated definitions, 27
[jaq](https://github.com/01mf02/jaq/tree/6ff4cef8c8ed6ad4bcf6684771e5776786896cfc/examples)
filters ([MIT](LICENSE-jaq)), five [zq](https://github.com/Enriquefft/zq/tree/794f544380df7be5ffae9ac192dbfffd5392580c/benchmarks/data)
cases and three event-log queries. The [shared Hirsel generator](../cli-corpus/main.hirsel) builds
the byte-identical 100,000-event NDJSON and 15 MB array fixtures for the
three event queries. Use `FILTER=@suite` to run only these queries. Other
inputs come from the upstream generator. If jaq is on `PATH` or supplied
with `JAQ`, it joins the timing run. Set `JAQ=` to omit it. Conformance
keeps the original four engines.
[SHA-256 checks](fixtures.sha256) cover every input file. Expected output hashes
come from jq 1.8.2 except for the empty stream specified above.

Each engine gets one verification run and three measured runs per filter.
The first engine rotates between rounds and filters. Each sample includes process startup,
stdin transfer, parsing, execution, output capture and exit. Checking SHA-256
is outside that interval. A deadline of 120 seconds, truncated pipes, a nonzero
exit or even one changed output byte invalidates the cell. The driver caps
stdout at 128 MiB for file datasets and 1 MiB otherwise, and stderr at 1 MiB.
This measures single-invocation wall time. Kova's published CPU times use
different batching for short filters.

Each invocation keeps a fresh `target/run.*/` directory with raw `results.tsv`,
side-by-side `summary.tsv`, CPU, compiler and CLI versions, hjq revision and
executable and manifest hashes. kjq identifies as jq 1.8.2 via `--version`.
Round zero verifies output. Compare only complete cells
on matching filters. Small process timings can vary substantially between runs.
