# Loopback comparison method

The four directories share [the build rules](compare.mk) and [the Linux process and timing helpers](driver.h). Each has its own pure Hirsel server and external C client. The client runs the same workload against each implementation, one server process at a time. Use a full checkout so the relative includes resolve.

Run `make check` or `make bench` inside one suite. The examples below use the CPU numbers from this run. Choose distinct physical cores within your CPU set. Only the proxy uses the upstream core.

```
make check SERVER_CPU=2 LOAD_CPUS=8,10 UPSTREAM_CPU=0
make bench SERVER_CPU=2 LOAD_CPUS=8,10 UPSTREAM_CPU=0
```

Use Linux with a C compiler, Make, pthreads, taskset, ps, procfs and a matching Hirsel toolchain on PATH. Set `HIRSEL=/path/to/hirsel` to choose another installation. The suite pages list additional system packages. Leave the loopback ports 32753 through 32757 free. Remove the suite's target directory when changing toolchains. The DNS package lock pins the only external Hirsel dependency.

## Reading the receipts

Round 0 checks both binaries and produces no scores. A benchmark runs this check first, then two interleaved pairs in Hirsel, peer, Hirsel, peer order for each workload. Each row starts a new server. A protocol mismatch, timeout, or unexpected process failure invalidates the run. The drivers validate the measured traffic too. These are closed-loop comparisons with fixed work counts. Latency includes client scheduling. Throughput includes client validation and thread teardown. The percentiles use nearest ranks on monotonic nanoseconds within each row. The tables show the two observations separately in run order, with no pooling across runs.

CPU percentages are differences in process CPU clocks over the measurement interval divided by wall time. One saturated CPU reads 100%. The threaded clients can use two. RSS covers the server process only, excluding kernel socket buffers and the load generator. Peak values use Linux VmHWM and include process startup. WebSocket memory uses live VmRSS with all sockets still open. Shared-host load and clock speed can change between pairs. Two short pairs describe these runs only.

## Recorded environment

26 December 2026, Core i9-13900, Linux 7.0.0-22-generic x86_64, CPUs 2 / 8,10 / 0 as above. GCC 15.2.0 with `-O3 -Wall -Wextra`, Hirsel release builds using the shared development toolchain (revision `e53f109959` at collection, compiler `5461c3fc47568db2a8bbfd659fa31cc68b26edb91f824353d2a17b1278f10bb6`). The binary digests in each suite identify the measured executables. Distribution packages supplied Redis, nginx, C libraries and headers. All connections use plaintext IPv4 loopback. These measurements give no TLS costs.

## CPU profiles

Each suite includes `binaries.sha256` and `profile.txt`. A separate diagnostic pass sampled all phases of the same workload, including startup and warmup. These figures are approximate shares of sampled user CPU time in each process, excluding kernel time and blocked time. The files retain the top twelve flat entries per process. For example, after building a suite, use the following commands with the process name shown in the profile.

```
perf record -q -e cpu-clock:u -F 997 -o target/cpu.data -- taskset -c 8,10 target/load bench 2 0
perf report --stdio --no-children -i target/cpu.data --percentage relative --comms server --sort dso,symbol
```
