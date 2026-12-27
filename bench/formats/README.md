# Byte formats

`hirsel.ai/archive`, `hirsel.ai/bitpack`, `hirsel.ai/scale` and the standard library's Base64 and hex, each against a usual implementation of the same format.

| Rows | Peer |
| --- | --- |
| `zip_*`, `tar_*`, `base64_*`, `hex_*` | The Go standard library |
| `bits_*` | [mas-bandwidth/serialize](https://github.com/mas-bandwidth/serialize), C++ |
| `scale_*` | [go-substrate-rpc-client](https://github.com/centrifuge/go-substrate-rpc-client) v4.2.1, and a checked C++ loop written for this directory |

Every engine reads the same generated files, repeats the case for the stated rounds and prints the time, a count and a checksum. A row fails when the engines disagree. Reading the input file is outside the timed part.

The Rust `parity-scale-codec` crate, which SCALE users normally run, is not measured. The C++ loop is a lower bound for that format, not a library.
