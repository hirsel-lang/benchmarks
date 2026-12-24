# Agentic Language Index

A [Hirsel](https://github.com/hirsel-lang/hirsel) entry for the
[Agentic Language Index](https://github.com/ParkerrDev/language-index), which translates 96 small
programs into every language it covers and compares the answers, speed, memory and source size.

**Status: local only.** Hirsel is not in the index, and nothing here is an official score. The
suite passes the index's own checker on all 96 tasks.

## Check it

You need x86-64 Linux, `curl`, `git`, `jq` and Python 3.11 or later. From this directory:

```sh
mkdir -p target/hirsel
curl -fsSL "$(jq -r .hirsel.url pins.json)" -o target/hirsel.tar.gz
echo "$(jq -r .hirsel.sha256 pins.json)  target/hirsel.tar.gz" | sha256sum -c
tar -xzf target/hirsel.tar.gz -C target/hirsel
target/hirsel/hirsel build --release tool --grant Exec=host -o target/language-index
target/language-index check --hirsel target/hirsel/hirsel
```

This takes a few seconds after the downloads. It fetches the index at the commit in
[pins.json](pins.json), translates its 96 programs to Hirsel, builds them and checks:

- every measured case and every published held-out case, with the index's own checker
- a second set of held-out inputs that the index has not published, chosen by `--seed TEXT`
- that the index's checker rejects the suite when one answer is changed
- every answer again, against the SHA-256 digests the index published

The index's checker fails a launch that gives a wrong answer, writes to standard error, exits with
another status than 0 or runs past its deadline.

## Measure it

```sh
target/language-index measure --hirsel target/hirsel/hirsel --cpu 2 --rounds 8
```

This also needs `gcc` and `taskset`, and `perf` for instruction counts. It runs the check, then
the index's C program and the Hirsel suite in turn on one CPU, and writes
`target/measurements.json`. [METHOD.md](METHOD.md) explains each number.

## Local results

One run on a Ryzen 9 5950X workstation with other work on it, one CPU, 24 rounds. These are not
official scores. [measurements.json](results/ryzen-5950x/measurements.json) has every task.

| | C, `gcc -O3` | Hirsel |
|---|---:|---:|
| All 96 tasks, elapsed | 66.6 ms | 69.9 ms |
| All 96 tasks, CPU | 57.1 ms | 60.1 ms |
| Startup, included in each task | 0.558 ms | 0.552 ms |
| All 96 tasks, elapsed less startup | 13.1 ms | 16.8 ms |
| Instructions, all tasks | 54.8 million | 109.8 million |
| Peak memory, median task | 1,700 KiB | 1,244 KiB |
| Source tokens, all kernels (o200k / cl100k / p50k) | 11,373 / 11,298 / 12,998 | 12,249 / 12,032 / 13,655 |
| Source tokens, whole program | 12,917 / 12,842 / 15,193 | 13,823 / 13,702 / 15,958 |
| Compile, no cache | 845 ms | 119 ms |
| Binary | 36,968 bytes | 116,560 bytes |

The median task takes 1.02 times as long in Hirsel. Startup hides most differences: without it, all
tasks together take 28% longer. `edit` is the furthest behind at 2.03 times C, then `pairs` and
`partition` at 1.31.

In `edit` and `pairs`, profiles put most samples on lines that read bytes or table cells in nested
loops. The code there checks each index and each addition. Every task's launch makes 329 to 331
allocations for its 160 inputs.

## How it works

- [suite/main.hirsel](suite/main.hirsel) is the program the index would launch. It reads a task
  number and inputs, and prints one answer per line.
- [tool/](tool/) parses the index's program definitions, writes them as Hirsel to
  `target/suite/kernels.hirsel`, and runs the checks and measurements. No task has its own rule.
- [stand-in/](stand-in/) hands the finished suite to the index's checker.

The translation keeps the index's variable names, 64-bit integers and C division. Hirsel's default
checks stay on: overflow, division by zero, a lossy conversion or an index out of bounds stops the
program.

## Attribution

The tasks, inputs, checker and C program are by the
[Agentic Language Index](https://github.com/ParkerrDev/language-index) author. That repository
states no license, so they are downloaded at the pinned commit, not copied here.
