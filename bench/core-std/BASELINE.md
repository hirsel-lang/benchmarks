# 40 live pairs on a shared Ryzen 9 5950X, 21 December 2026

Direct / reference in each cell. The peer is OpenSSL 3.0.13 except for libzstd 1.5.5 and ring 0.17.14. CPUs 0 and 1, native dispatch, release Direct compiler `eddf08b5eebb7213a6d864e0d312d5c9b43941586e5f3a645b3fbc0b99d245b2`. These local measurements guide investigation. Use [the runner](LIVE.md) on reserved cores for qualification.

| Five-sample median per operation | Wall µs | Client CPU µs | Server CPU µs |
|---|---:|---:|---:|
| SHA-256, 64 KiB | 524.65 / 39.37 | 525.39 / 40.33 | — |
| SHA-384, 64 KiB | 1,943.19 / 127.06 | 1,943.71 / 128.10 | — |
| Ed25519 verify, 64 B | 2,541.39 / 151.75 | 2,542.89 / 153.87 | — |
| X25519 keygen, agreement and HMAC | 18,469.36 / 135.91 | 18,467.05 / 137.48 | — |
| zstd decode, 64 KiB | 623.30 / 51.01 | 623.29 / 51.91 | — |
| TLS 1.3 AES-128-GCM handshake | 49,408.04 / 1,021.72 | 49,104.97 / 640.93 | 547.98 / 478.33 |
| TLS 1.3 AES-256-GCM handshake | 57,044.83 / 1,289.24 | 56,899.67 / 960.60 | 552.12 / 493.51 |

| One observation per arm | 1,200 B (µs) | 16 KiB (µs) | 8 MiB (ms) | 8 MiB client instructions/B | 8 MiB client CPU (ms) |
|---|---:|---:|---:|---:|---:|
| AES-128-GCM seal | 3,205.86 / 16.24 | 57,153.53 / 14.42 | 17,393.07 / 11.37 | 23,450.43 / 2.40 | 17,369.95 / 8.41 |
| AES-128-GCM open | 13,339.44 / 10.49 | 31,307.63 / 19.57 | 20,811.18 / 8.34 | 23,450.47 / 2.40 | 20,702.61 / 8.35 |
| AES-128-GCM get | 3,264.88 / 53.20 | 60,316.78 / 98.41 | 22,752.42 / 22.58 | 23,461.77 / 2.72 | 19,138.61 / 10.83 |
| AES-128-GCM put | 2,965.71 / 64.82 | 39,085.08 / 88.16 | 18,538.08 / 14.29 | 23,451.23 / 2.65 | 18,523.35 / 13.36 |
| AES-256-GCM seal | 5,108.15 / 11.10 | 42,087.95 / 16.37 | 31,118.11 / 8.64 | 32,382.71 / 2.72 | 30,996.89 / 8.65 |
| AES-256-GCM open | 5,105.01 / 10.74 | 44,256.43 / 13.29 | 24,645.57 / 6.46 | 32,382.75 / 2.71 | 24,626.75 / 6.51 |
| AES-256-GCM get | 5,702.95 / 84.91 | 42,617.91 / 91.17 | 29,519.83 / 18.47 | 32,394.24 / 3.03 | 28,563.38 / 7.97 |
| AES-256-GCM put | 5,646.53 / 64.74 | 49,024.17 / 83.51 | 21,854.93 / 12.52 | 32,383.67 / 2.97 | 21,840.61 / 11.89 |
| ChaCha20-Poly1305 seal | 92.92 / 24.25 | 1,610.43 / 22.35 | 832.79 / 9.77 | 649.29 / 5.00 | 832.56 / 9.81 |
| ChaCha20-Poly1305 open | 126.87 / 26.16 | 1,585.92 / 26.59 | 823.79 / 11.25 | 649.34 / 5.00 | 823.61 / 11.29 |

Established GET and PUT use one warmup transfer on the same connection. The server forced one suite per case. A ChaCha-only TLS 1.3 server rejected Direct with no shared cipher. ChaCha record operations passed. Masking OpenSSL alone on a separate 1,200 B AES-128-GCM seal changed its instruction count from 5.38 to 116.94 per byte. Direct hardware dispatch is unconfirmed.

| 1,200 B QUIC, median of five 1,024-packet samples | Direct / ring fused routine, ns per packet | Allocation entries per batch |
|---|---:|---:|
| packet-seal | 2,590,374.2 / 221.4 | 0 / 0 |
| packet-open | 2,442,389.7 / 188.4 | 0 / 0 |
| packet-open-into | 2,307,976.5 / 613.1 | 0 / 0 |

All three exceeded the 30 ns allowance. The ring clock covers the fused payload routine. Direct includes nonce, AAD and tag work. The compiler rejected `packet.seal_into` outside the native subset. Full packet certification remains blocked.

Separate allocation probes on one X25519 operation recorded 6 Direct entries and 52 OpenSSL callbacks. For 8 MiB AES-128-GCM GET, the clients recorded 2 / 516 and the servers 1,540 / 1,540. The two allocation counters cover different APIs.

The table uses completed operation groups before cycle reporting was added. A subsequent combined smoke run stopped at the host load guard. Its partial data is excluded.

# RSA private-key operations on a drained i9-13900, 22 December 2026

CPUs 2 and 4, load below 1.4, median of nine samples per arm with the first arm rotating. Direct is Hirsel `25dc144a75`, kit `2acc1b31c1ee`. The controls are OpenSSL 3.5.5 and ring 0.17.14 with rustls 0.23.46. Run with `./pair --only rsa --samples 9 --cores 2,4`.

| CPU µs per operation | Direct | OpenSSL | ring | Direct / OpenSSL | Direct / ring |
|---|---:|---:|---:|---:|---:|
| RS256 sign, 2048 | 381.6 | 362.7 | 351.1 | 1.05 | 1.09 |
| RS256 sign, 3072 | 1,114.0 | 1,113.0 | 1,091.7 | 1.00 | 1.02 |
| RS256 sign, 4096 | 2,503.2 | 2,525.1 | 2,511.0 | 0.99 | 1.00 |
| TLS 1.3 server handshake, 2048 | 458.0 | 464.3 | 408.5 | 0.99 | 1.12 |
| TLS 1.3 server handshake, 3072 | 1,191.8 | 1,216.8 | 1,150.4 | 0.98 | 1.04 |
| TLS 1.3 server handshake, 4096 | 2,622.8 | 2,637.8 | 2,575.4 | 0.99 | 1.02 |

| Wall µs per handshake, client included | Direct | OpenSSL | ring |
|---|---:|---:|---:|
| 2048 | 538.7 | 596.3 | 546.4 |
| 3072 | 1,288.0 | 1,365.3 | 1,305.3 |
| 4096 | 2,738.9 | 2,808.8 | 2,754.0 |

ring does not blind the base, and Direct and OpenSSL do. All three check the signature before release. Hirsel's RSA private-key code has had no external audit and carries no production or 1.0 security claim. See [RSA private-key protection](LIVE.md#rsa-private-key-protection).
