# Byte formats

`hirsel.ai/archive`, `hirsel.ai/bitpack`, `hirsel.ai/scale` and the standard library's Base64 and hex, each against a usual implementation of the same format. The Snappy cases measure Hirsel on inputs with known answers.

| Rows | Peer |
| --- | --- |
| `zip_*`, `tar_*`, `base64_*`, `hex_*` | The Go standard library |
| `bits_*` | [mas-bandwidth/serialize](https://github.com/mas-bandwidth/serialize), C++ |
| `snappy_*` | Hirsel only, with checked output or typed refusals |
| `scale_*` | [go-substrate-rpc-client](https://github.com/centrifuge/go-substrate-rpc-client) v4.2.1, and a checked C++ loop written for this directory |

Every engine reads the same generated files, repeats the case for the stated rounds and prints the time, a count and a checksum. A row fails when the engines disagree. Reading the input file is outside the timed part.

The Rust `parity-scale-codec` crate, which SCALE users normally run, is not measured. The C++ loop is a lower bound for that format, not a library.

## Raw Snappy blocks

The decoder reuses its destination across blocks. Input generation, encoding and
a check of every decoded block against the original SHA-256 digest happen before
the timer starts. The timed loop reports bytes decoded. The refusal row checks
each fault and the original destination on every iteration and reports the
number of expected refusals.

| Case | Input |
| --- | --- |
| `snappy_text` | The generated text archive, encoded as one block |
| `snappy_noise` | The generated 8 MiB noise file, encoded as one block |
| `snappy_close` | Eight-byte copies at distances 1 through 15 |
| `snappy_short` | Eight-byte copies at distance 24 |
| `snappy_overlap` | 64-byte copies at distances 1 through 15 |
| `snappy_tiny` | A four-byte literal and a nine-byte overlapping copy |
| `snappy_refused` | Bad offsets, truncation, length mismatch, output limits and length overflow |

To replay real blocks, run `./formats-hirsel snappy_pages 7` from the setup
directory. Supply `in/pages.snappy` as a sequence of records. Each record has
a little-endian 32-bit block size, a little-endian 32-bit output size, 32 raw
bytes of SHA-256 over the expected output and the original raw block, including
its Snappy length prefix. Use the container's own size and an independent
decoder for the digest. The standard rows run without a downloaded corpus.
