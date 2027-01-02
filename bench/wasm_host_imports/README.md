# Contained Wasm calls

Build from this directory on Linux. Use one allowed CPU on the measurement
host. Keep the report and the host's CPU description together under the
hirsel-perf data grant. The manifest declares both pinned modules and
read-only access to `/proc/self`. Set `HIRSEL_SOURCE` to a Hirsel checkout
containing the pinned guest and install WABT for `wat2wasm`. Stage the
package with both guests before building it. Keep the executable and
evidence in the current directory.

```sh
stage=$(mktemp -d)
cp *.hirsel hirsel.lock "$stage/"
wat2wasm reply.wat -o "$stage/reply.wasm"
git -C "$HIRSEL_SOURCE" show 3da3a31e764ae29cfb97475a0304459afdc7bf71:core/programs/wasm_laws/box.wasm > "$stage/box.wasm"
cp hirsel.hdata.in "$stage/hirsel.hdata"
hirsel build "$stage" -o wasm
mkdir -p evidence
taskset -c "$CPU" ./wasm > evidence/wasm.txt
cp /proc/cpuinfo evidence/cpuinfo
hirsel-perf inspect wasm_host_imports evidence/wasm.txt
hirsel-perf run wasm_host_imports --evidence evidence --commit "$SHA" --host "$HOST"
```

Use the full compiler commit and the configured measurement host ID. Inspect
only reads the report. Run records the eight rows in the ledger.

Each of 4096 roundtrips sends eight consecutive little-endian u64 words
starting at 8 times the request index. One owned instance initializes the
mask in its imported memory. The guest reserves a 64-byte loan, calls the
host allocator for a separate result and uses a host callback to XOR the
first byte with 0x5a. The timer surrounds only the exchange. Every reply
must match byte for byte and the concatenation must have SHA-256
`4d0e16690de054ca80f949072072d145319f345878c9f98c7d48a49a541bf5c3`.

The lifecycle trials use the pinned box.wasm and callbacks from
`core/programs/wasm_laws`. For each mode, 256 fresh tasks each time three
batches of 64 calls. Memory sums a copied 4096-byte ramp. Callback invokes
the clock import and expects status 52. Cold includes instantiation, reuse
keeps the instance, and reset includes instantiation after a checked
out-of-bounds trap. Counter reads and the trap are outside the timers.
The counters must be 65, 130 and 65 in every task.

Each RESULT line gives the phase, sample count, calls per sample, total ns,
integer ns/call, nearest-rank p99 in ns, digest or entry count, then the
sorted sample durations in ns. The p99 covers one call for roundtrip and
a whole batch for lifecycle. The final RSS line gives the process peak in
bytes across all modes, read from VmHWM.
