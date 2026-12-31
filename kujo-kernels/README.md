# Kujo-derived numeric and JSON kernels

Run `make check HIRSEL=/path/to/hirsel` in this directory with Go 1.21 or
later. The check builds Hirsel and Go, generates the JSON fixture once, checks
its SHA-256, verifies valid and invalid JSON fixtures, and compares each
program’s eight results against [the answers](expected.txt).

The [portable workload](workload.json) times each process on one CPU. It
measures wall time, user instructions, cycles and peak RSS. The JSON row
includes reading the file, parsing a full tree and counting the outer array
in both languages. Sort includes filling a two-million-element list, calling
each language’s ordered integer sort, checking monotonic order and hashing
every sorted element.

| Row | What the work field counts |
| --- | --- |
| tail-lcg | 50,000,000 state transitions |
| jump-lcg | 26 rounds of affine composition |
| vector-sum | 1,000,000 writes and 500 full reductions, 501,000,000 elements |
| hoisted-vector-sum | 1,000,000 writes and one full reduction, 2,000,000 elements |
| json-count | 7,827,791 input bytes across 100,000 objects |
| mandelbrot | 4,000,000 pixels, each capped at 200 iterations |
| collatz | 1,000,000 starting integers, including both endpoints |
| sort | 2,000,000 integers |

Keep the fold and hoisted controls separate from the six faithful rows.
They compute the same answers with different algorithms. The short jump
control includes process startup. This suite never runs Kujo.

See [provenance](PROVENANCE.md) for the upstream inputs and answers.
