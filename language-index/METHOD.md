# Method

## What `measure` reports

Each task is launched as the index launches it: 40 inputs, four times over, in one process. The C
program and the Hirsel suite take turns on one CPU, and the order swaps every round. Every launch
must give the right answers.

| Number | Source |
|---|---|
| Elapsed and CPU time | The index's own timer, median of `--rounds` launches, including process startup |
| Startup | The same for one input to the first task, median of 40 launches |
| Peak memory | The index's own reader, one launch |
| Instructions | `perf stat -e instructions:u`, one launch; `null` where `perf` cannot count |
| Allocations | `hirsel prof run --mem=exact` in a separate launch, Hirsel only |
| Tokens | Three published vocabularies: o200k, cl100k and p50k, for each task and for the whole source |
| Compile time | Median of five compiles without a cache |
| Binary size | The file as built, not stripped |

The C program is built with the index's own command, `gcc -O3`. Hirsel is built with
`hirsel build --release`. Hirsel's standard library comes compiled in the release, as the C library
does.

The token counter must first reproduce every count the index published for C. The whole-source
count for Hirsel covers the driver and all kernels.

Allocations have no counterpart for C here. Its program never calls an allocator itself, and the
index does not count allocations.

A process takes about half a millisecond to start, which is most of the time for most tasks. Compare
a task's elapsed time with startup before reading anything into a ratio.

## Why this is not an official run

The index times all languages together in one session and publishes them as an edition. A local run
differs in machine, load and set of languages, so its numbers cannot be placed in the index's table.

The index also expects a port to be a Python module that prints the program in the new language.
This repository's translator is written in Hirsel, so `tools/try.py` runs with the index's own
starter port and a stand-in for its compiler that delivers the finished Hirsel suite. The answers,
launches and deadlines are checked in full. The index's review of a port's source is not.

## What would let the index run a port like this

A port could be a data file instead of a Python module. These fields would be enough:

- name, version, source repository, revision and license
- the compiler's download URL and SHA-256
- the build command, the files it writes and the command to launch
- the source file, and how to find each task's function in it for the token count

The index would run the build command in a clean folder, check the listed files and launch the
result as it does today. A port could then use any language for its translator, and the index would
not run a port's Python inside its own process.
