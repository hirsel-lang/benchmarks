#include <arpa/inet.h>
#include <netinet/tcp.h>
#include <sys/socket.h>

static const char *suites[] = {"none", "TLS_AES_128_GCM_SHA256", "TLS_AES_256_GCM_SHA384",
                               "TLS_CHACHA20_POLY1305_SHA256"};
static SSL_CTX *context(bool server, int suite) {
    SSL_CTX *ctx = SSL_CTX_new(server ? TLS_server_method() : TLS_client_method());
    CHECK(ctx && SSL_CTX_set_min_proto_version(ctx, TLS1_3_VERSION));
    CHECK(SSL_CTX_set_max_proto_version(ctx, TLS1_3_VERSION));
    CHECK(SSL_CTX_set_ciphersuites(ctx, suites[suite]));
    CHECK(SSL_CTX_set1_groups_list(ctx, "X25519"));
    SSL_CTX_set_session_cache_mode(ctx, SSL_SESS_CACHE_OFF);
    if (server) {
        CHECK(SSL_CTX_set_num_tickets(ctx, 0));
        CHECK(SSL_CTX_use_certificate_chain_file(ctx, "leaf.pem") == 1);
        CHECK(SSL_CTX_use_PrivateKey_file(ctx, "leaf.key", SSL_FILETYPE_PEM) == 1);
        CHECK(SSL_CTX_check_private_key(ctx));
    } else {
        SSL_CTX_set_verify(ctx, SSL_VERIFY_PEER, NULL);
        CHECK(SSL_CTX_load_verify_locations(ctx, "ca.pem", NULL));
    }
    return ctx;
}

static SSL *session(SSL_CTX *ctx, int fd) {
    int yes = 1;
    CHECK(!setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &yes, sizeof(yes)));
    SSL *s = SSL_new(ctx);
    CHECK(s && SSL_set_fd(s, fd));
    return s;
}

static void negotiated(SSL *s, int suite) {
    CHECK(SSL_version(s) == TLS1_3_VERSION && !SSL_session_reused(s));
    CHECK(SSL_get_negotiated_group(s) == NID_X25519);
    CHECK(!strcmp(SSL_get_cipher_name(s), suites[suite]));
}

static int listen_local(struct sockaddr_in *addr) {
    *addr = (struct sockaddr_in){.sin_family = AF_INET, .sin_addr.s_addr = htonl(INADDR_LOOPBACK)};
    int fd = socket(AF_INET, SOCK_STREAM | SOCK_CLOEXEC, 0);
    CHECK(fd >= 0 && !bind(fd, (void *)addr, sizeof(*addr)) && !listen(fd, 1));
    socklen_t len = sizeof(*addr);
    CHECK(!getsockname(fd, (void *)addr, &len) && ntohs(addr->sin_port) >= 1024);
    return fd;
}

static void transfer(SSL *s, Job *j, bool server, unsigned char *rx,
                     const unsigned char *expected) {
    size_t n = server ? j->in_len : j->wire_len;
    if (!server)
        CHECK(SSL_write(s, j->input, j->in_len) == (int)j->in_len);
    for (size_t pos = 0; pos < n;) {
        int got = SSL_read(s, rx + pos, n - pos);
        CHECK(got > 0);
        pos += got;
    }
    CHECK(!memcmp(rx, expected, n));
    if (server)
        CHECK(SSL_write(s, j->wire, j->wire_len) == (int)j->wire_len);
}

static void tls_client(Job *j, struct sockaddr_in addr) {
    SSL_CTX *ctx = context(false, j->suite);
    int fd = socket(AF_INET, SOCK_STREAM, 0);
    CHECK(fd >= 0 && !connect(fd, (void *)&addr, sizeof(addr)));
    SSL *s = session(ctx, fd);
    CHECK(SSL_set_tlsext_host_name(s, "localhost") && SSL_set1_host(s, "localhost"));
    unsigned char *rx = buffer(j->wire_len), *expected = buffer(j->wire_len);
    memcpy(expected, j->wire, j->wire_len);
    if (j->handshake)
        start();
    CHECK(SSL_connect(s) == 1 && SSL_get_verify_result(s) == X509_V_OK);
    if (j->handshake)
        stop();
    negotiated(s, j->suite);
    if (!j->handshake) {
        transfer(s, j, false, rx, expected);
        start();
        for (size_t i = 0; i < j->count; i++)
            transfer(s, j, false, rx, expected);
        stop();
    }
    free(rx);
    free(expected);
    SSL_free(s);
    SSL_CTX_free(ctx);
    close(fd);
}

static void objects(Job *j) {
    if (j->handshake)
        return;
    bool put = !strcmp(j->op, "put");
    j->input = buffer(j->size + 256);
    j->wire = buffer(j->size + 256);
    j->in_len = sprintf((char *)j->input,
                        "%s /object HTTP/1.1\r\nHost: localhost\r\nContent-Length: %zu\r\n\r\n",
                        put ? "PUT" : "GET", put ? j->size : 0);
    j->wire_len =
        put ? sprintf((char *)j->wire, "HTTP/1.1 204 No Content\r\n\r\n")
            : sprintf((char *)j->wire, "HTTP/1.1 200 OK\r\nContent-Length: %zu\r\n\r\n", j->size);
    unsigned char *payload = put ? j->input + j->in_len : j->wire + j->wire_len;
    pattern(payload, j->size);
    if (put)
        j->in_len += j->size;
    else
        j->wire_len += j->size;
    save("request", j->input, j->in_len);
    save("response", j->wire, j->wire_len);
}
