# JSON DOM throughput

Run `make measure CPU=25` on Linux with Hirsel, GNU Make, taskset, awk, a C++17 compiler and
the simdjson development package. The default run needs no network. Use
`make measure DATA=/path/to/jsonexamples CPU=25` to supply all three named JSON files.
For a static Ubuntu installation set `SIMDJSON_LIBS=-lsimdjson_static`.

[Hirsel](main.hirsel) generates a GeoJSON polygon with 100,001 coordinate pairs, 8,000 UTF-8
statuses with escapes and 64-bit IDs, and a catalog of 4,000 events and 12,000 performances.
Each executable reads one file into memory before measuring a fresh DOM parse, a complete
ordered traversal and compact serialization. Timing excludes file I/O and verification.
The [peer](peer.cpp) uses simdjson's DOM API. Parsing includes its tape allocation.
Hirsel stores numeric spellings in the DOM, so the walk pays for numeric conversion and
serialization can reuse the original digits. simdjson converts numbers during parsing.

The walk mixes type tags, container boundaries, keys, decoded string bytes, exact integers
and binary64 bits into a 64-bit checksum. Every pair must agree on input sizes and checksums.
Both serialized documents must also parse back to the original simdjson rendering.
Generated coordinates are exact multiples of 1/1024, so the generated run also compares
both output files byte for byte. Supplied files can use different decimal spellings.

## Measurements

Three alternating Hirsel and simdjson runs on CPU 25 of a shared Intel Core i9-13900,
Linux x86-64, Hirsel `e53f109959` release and simdjson 4.2.4 with GCC 15.2 `-O3`.
Cells give median milliseconds and decimal GB/s. Parse and walk use input size,
serialization uses each output size. The command also prints decimal MB/s.

| Generated input | Stage | Hirsel ms / GB/s | simdjson ms / GB/s |
|---|---|---:|---:|
| canada | Parse | 15.205 / 0.207 | 5.848 / 0.539 |
| | Walk | 10.446 / 0.302 | 1.174 / 2.684 |
| | Serialize | 5.747 / 0.548 | 14.291 / 0.220 |
| twitter | Parse | 8.208 / 0.189 | 2.724 / 0.569 |
| | Walk | 2.737 / 0.566 | 1.862 / 0.832 |
| | Serialize | 3.949 / 0.386 | 3.213 / 0.475 |
| citm_catalog | Parse | 12.063 / 0.148 | 3.972 / 0.450 |
| | Walk | 3.782 / 0.472 | 2.389 / 0.748 |
| | Serialize | 5.047 / 0.354 | 3.393 / 0.527 |

[Checksums](results/answers.txt) · [SHA-256](results/files.sha256) · [Samples](results/samples.txt)
in engine, round, input, bytes, checksum, parse ns, walk ns, serialize ns, output bytes order.

[Canada](https://github.com/miloyip/nativejson-benchmark/blob/master/data/canada.json)
and the [simdjson examples](https://github.com/simdjson/simdjson/tree/master/jsonexamples)
for twitter and citm_catalog also passed. See the [supplied checksums](results/supplied.txt),
[hashes](results/supplied.sha256) and [samples](results/supplied-samples.txt).
Canada's longer decimals made the traversal much more expensive at 108.936 ms versus
0.606 ms. A separate release profile showed samples in `std.float.rounded64` and
`std.float.decide` under numeric conversion. The two Canada outputs differed in decimal
spelling but passed both the binary64 checksum and round trip.
