# JSON recognition, token walking, DOM and typed decoding

The five upstream inputs come from [korulang/koru-benchmarks, revision 67a2c9c](https://github.com/korulang/koru-benchmarks/tree/67a2c9cd196c0033ef9c668aa6db018753dabb94/suites/json-parse/data)
under [MIT](LICENSE.koru). The [checksums](inputs.sha256) also cover local controls.

Run `make check HIRSEL=/path/to/hirsel GO=/path/to/go` on Linux with GNU Make,
bash and coreutils. Then `target/hirsel full data/uniform.json` or
`target/go full data/uniform.json` measures one batch. The [portable workload](workload.json)
runs both engines with one warmup and three measured batches. Go uses its standard
`encoding/json` package and one scheduler thread.

| Mode | Input | Hirsel | Go | Checked answer per pass |
|---|---|---|---|---|
| recognize | doc | Validated raw span | Valid plus whitespace trimming | Span length and end offset |
| tokens | doc | Cursor visitors | Decoder.Token with UseNumber | Ordered digest of 4,312 tokens |
| dom | doc | Region-backed Json | Decoder.Decode with UseNumber | Structural digest of the complete tree |
| partial | doc | Prepared metadata format | Unmarshal into metadata | Upstream sink 12 and a digest of name and version |
| full | uniform | Prepared users format | Unmarshal into records | Upstream sink 107669273 and a digest of all fields |

All rows read the input once. Each batch executes 128 independent passes on the
same bytes, replacing the upstream three-second loop with fixed work for instruction
comparisons. `parse_ns` sums parser intervals, including token consumption in the
tokens row. `batch_ns` includes parsing, consumption of the decoded value, per-pass
timing and disposal. The runner checks two disjoint phases, parsing and the remaining
batch time (`other_ns`). File I/O and schema preparation are
outside both. Process wall time and counters cover the whole invocation. Compare
only matching modes and fixtures. Hirsel reads UTF-8 before timing. Both
implementations use the supplied valid UTF-8 and unique object keys.

The [answer file](expected.txt) records mode, input byte count, checksum and detail
for one pass. Both programs must match it byte for byte before measurement.
Digests mix a tag, length and UTF-8 bytes for strings and number spellings. Object
members in the DOM digest combine by addition so Go map iteration order is immaterial.
The typed digest includes binary64 score bits, active flags and tag contents.
Both engines exercise left- and right-nested arrays, long prose, reordered and escaped
keys and a misleading metadata prefix. They must reject a malformed skipped array,
trailing data and a wrong metadata field type. The portable runner checks exact
batch sums, input bytes, pass count, processed bytes and positive phase durations.
