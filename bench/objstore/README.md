# Direct object transfer and TLS 1.3

Build the [live pair](../core-std/LIVE.md) from the benchmark repository root.
Use the same compiler, OpenSSL, ring sources, host and two physical cores
for the whole run.

    make -C bench/core-std -j 2 HIRSEL=/absolute/path/to/hirsel all
    cd target/live
    ./pair --only objstore --aes-tls --smoke
    ./pair --only objstore --aes-tls --cores 0,1 --samples 5
    ./pair --only objstore --aes-tls --cores 0,1 --alloc

The current bare Direct TLS client offers AES-128-GCM and AES-256-GCM.
Omit `--aes-tls` to require ChaCha20-Poly1305 too. Failure to negotiate
the requested cipher fails the run. A separate raw record case can use
ChaCha even when the handshake cannot.

The shipping Direct client and live OpenSSL client each connect to the
same loopback OpenSSL server implementation. Each arm gets a fresh TCP
connection, a full TLS 1.3 handshake with certificate and hostname checks,
X25519 and no tickets. The handshake case starts after TCP connection and
ends when the handshake completes. Established GET and PUT cases send a
warmup object first and reuse that connection throughout the sample. Both
clients send identical HTTP/1.1 bytes and both ends compare the entire
received stream to independently prepared request and response bytes.
The server holds the object in memory. Sizes are 1,200 bytes, 16 KiB and
8 MiB. The established interval excludes handshake and disk I/O.

The runner builds from this tree using the installed Direct compiler and
system libraries. It needs no archived test platform or external relay.
