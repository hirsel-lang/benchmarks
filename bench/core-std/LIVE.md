# Live crypto and compression controls

Use a private working directory in this checkout on Linux x86-64. The kit
uses the installed release Direct compiler, system OpenSSL 3 headers and
libraries, libzstd.so.1, a C compiler and ring 0.17.14 sources. Set `RING`
to that source directory if it is outside the local registry. Cargo builds
`ring-rsa`, the ring arm of the RSA rows, offline from the locked crates in
the local registry. No archived test platform runs. The compiler path should be absolute.
Use a fresh output directory, given as `OUT`, when changing compiler or ring versions.
The kit generates a private localhost CA and renews the chain on build
when the leaf has under an hour left. See the [baseline](BASELINE.md).

    make -C bench/core-std -j 2 HIRSEL=/absolute/path/to/hirsel all
    cd target/live
    ./pair --smoke --aes-tls
    ./pair --only core-std --cores 0,1 --samples 5
    ./pair --only objstore --aes-tls --cores 0,1 --samples 5
    ./pair --alloc --aes-tls --cores 0,1
    ./pair --only rsa --cores 2,4 --samples 9
    ./pair --only packet --cores 0,1 --samples 5 --strict-packet
    ./pair --only packet --cores 0,1 --alloc --strict-packet

The first core runs the client or primitive, the second the server or
coordinator. Choose available CPUs on different physical cores. The kit
takes an exclusive run lock, rejects one-minute load at or above 28 before
a pair, and does not reserve those CPUs from other workloads. Use exclusive
machine scheduling for qualification. Keep each CSV with its stderr
metadata, both binary identities, CPU model and harness revision. A nonzero
exit fails the run. Only a completed set of samples can establish a
threshold failure. Discard partial sets after any execution or validation error.

## Selecting a comparison

`--only` takes one family above or a single operation from the `live`
fields of [cases.json](cases.json). The frozen whole-kit rows keep their
original oracles. Select a payload with `--bytes 1200`, `--bytes 16384`
or `--bytes 8388608`. Select one cipher with `--suite 1` for AES-128-GCM,
`--suite 2` for AES-256-GCM or `--suite 3` for ChaCha20-Poly1305.
The default requires all three suites. `--aes-tls` explicitly excludes
ChaCha handshake and stream cases on Direct clients that cannot negotiate
that suite. Its record cases still run. See [objstore](../objstore/README.md)
for connection lifetime and the handshake boundary.

Each ordinary pair has one discarded warmup per arm, then an odd number
of alternating AB/BA samples. `--smoke` requests a single operation per
sample and no discarded pair, and runs at any load: it checks results and
gives no figures. The established stream still warms up.
`--max-ratio X` enforces a caller-supplied ceiling on the ratio of
median client wall times to live peer medians per selected case, with at
least five samples. Use it with one specific operation or a family other
than packet. No ratio is computed from server CPU. The CSV contains raw
batches. Divide wall and CPU nanoseconds by iters for per-operation costs.
Instruction and cycle columns report user-mode counts per application
byte, or per handshake for a zero-byte handshake row. Each TLS row counts
the one handshake on its connection, including when setup was untimed.
Counters span the READY/STOP gate and include the gate transition. The client wall interval
is inside that gate. Multiplexed or unavailable counters fail the run.

Native-default rows compare the two installed implementations on the same
host with ordinary dispatch. A hardware-capable CPU alone cannot establish
that Direct selected a hardware implementation. For a separate OpenSSL
software control run, for example,

    OPENSSL_ia32cap=0:0 ./pair --only seal --suite 1 --bytes 16384 --openssl-software --samples 5

This masks the OpenSSL capabilities in both OpenSSL endpoints and leaves
Direct unchanged. Compare dispatch classes separately. The runner refuses
any unlabelled OpenSSL mask. The ring path always requires VAES and
VPCLMULQDQ and is excluded from software controls.

## Parity and counters

* `seal` and `open` use the shipping secret AEAD functions and live EVP.
  Both process identical five-byte TLS 1.3 AAD, application bytes, inner
  type, sequence-derived nonce and 16-byte tag. The 8 MiB shape spans 512
  records. Keys and output capacity are prepared before the gate. Every
  byte of every result is checked against the live fixture after STOP.
* `sha256` and `sha384` hash the same 64 KiB input and compare every
  digest. `ed25519` requires a rejected altered signature before verifying
  each 64-byte message. `x25519` includes fresh key generation, agreement
  and an HMAC proof. The coordinator independently derives and checks the
  proof for every public share. `zstd` decodes a live level-3 frame to
  the same 64 KiB bytes with reusable decoder contexts and full comparison.
* `--alloc` runs separately. Per-process Linux execution counters count
  calls to the Direct allocation entry points for blocks, admitted blocks,
  regions and region slots. An image that uses no region has no region
  entries, so only the first two are counted. They require a symbol-bearing Direct ELF
  and four free hardware breakpoints. The OpenSSL and libzstd peers count
  their library allocation and resize callbacks. These counts cover only the named
  entry points. They do not measure heap bytes or all system allocations.
  The server has its own counter. Do not mix instrumented times into timing
  samples. Use the X25519 case as a positive allocation control.
* `packet` uses the RFC 9001 client Initial keys and 1,200 payload bytes.
  Every arm does the whole packet: key lookup, nonce, AAD, payload, tag and
  header protection with a four-byte packet number. Only this group links
  the measured path to ring's fused x86-64 routine, driven the way ring's
  own seal and open drive it. Keys are expanded and buffers prepared outside
  the clock. All outputs are checked against the EVP packet after timing.
  `--strict-packet` checks zero allocations in allocation mode and at most
  30 additional ns per packet in timing mode. Run both.
* `rsa` covers private-key operations at 2048, 3072 and 4096 bits, with a fresh
  key per pair and three arms: Direct, OpenSSL and ring. Each sample rotates which arm runs first.
  `--max-ratio` compares Direct with OpenSSL.
  * `rsaN-sign` makes RS256 signatures of one 64-byte message. All arms load the
    key and sign once before the gate, and all must produce OpenSSL's signature.
  * `serve-rsaN` accepts full TLS 1.3 handshakes with X25519, AES-128-GCM, an
    RSA-PSS SHA-256 signature and no tickets. The measured process is the
    server: `tls.accept`, `SSL_accept` or rustls 0.23.46 on ring. It runs on the
    first core. The client is always OpenSSL on the second core, and it verifies the
    certificate, signature scheme and key size. One handshake precedes the gate.
    Compare the server CPU columns. Wall time includes the client's work.

## RSA private-key protection

The arms do not do the same protective work, so state this beside any RSA number:

| Arm | Base blinding | Signature checked with the public key before release |
|---|---|---|
| Hirsel Direct | yes, fresh for each operation | yes, a mismatch releases nothing |
| OpenSSL 3.5.5 | yes, squared between operations and renewed every 32 | yes, a mismatch is recomputed without CRT |
| ring 0.17.14 | no | yes, a mismatch is an error |

Hirsel's RSA private-key code has had no external audit. It carries no production or
1.0 security claim until it has one, and these rows measure speed only.
