#define CLIENTS 64
#include "../resp-kv/driver.h"
#include <curl/curl.h>
#include <event2/event.h>
#include <event2/buffer.h>
#include <event2/bufferevent.h>
#include <event2/http.h>
#include <event2/keyvalq_struct.h>
#include <openssl/evp.h>
#include <stdatomic.h>

#define MAX_BODY 4194304
#define CHUNK 16384
#define REQUESTS 64
static unsigned char body[MAX_BODY], digest[32];
static int size, requests, ack;
static ns samples[CLIENTS * REQUESTS];
static atomic_int ports[65536];

struct stream {
    struct evhttp_request *req;
    int pos, len, probe;
};
static void part(struct evhttp_connection *conn, void *arg) {
    (void)conn;
    struct stream *s = arg;
    if (s->probe && s->pos == CHUNK) {
        struct pollfd f = {ack, POLLIN, 0};
        char ch;
        CHECK(poll(&f, 1, 3000) == 1 && read(ack, &ch, 1) == 1 && ch == '!');
    }
    if (s->pos == s->len) {
        evhttp_send_reply_end(s->req);
        free(s);
        return;
    }
    struct evbuffer *out = evbuffer_new();
    CHECK(out && !evbuffer_add_reference(out, body + s->pos, CHUNK, NULL, NULL));
    s->pos += CHUNK;
    evhttp_send_reply_chunk_with_cb(s->req, out, part, s);
    evbuffer_free(out);
}
static void serve(struct evhttp_request *req, void *arg) {
    (void)arg;
    const char *path = evhttp_request_get_uri(req);
    int probe = !strcmp(path, "/bytes/probe");
    int n = probe                             ? 65536
            : !strcmp(path, "/bytes/65536")   ? 65536
            : !strcmp(path, "/bytes/1048576") ? 1048576
            : !strcmp(path, "/bytes/4194304") ? 4194304
                                              : 0;
    CHECK(n && evhttp_request_get_command(req) == EVHTTP_REQ_GET);
    struct evhttp_connection *conn = evhttp_request_get_connection(req);
    int fd = bufferevent_getfd(evhttp_connection_get_bufferevent(conn));
    int on = 1;
    CHECK(!setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &on, sizeof on));
    char *address, port[16];
    uint16_t src;
    evhttp_connection_get_peer(conn, &address, &src);
    snprintf(port, sizeof port, "%u", src);
    CHECK(!evhttp_add_header(evhttp_request_get_output_headers(req), "X-Origin-Port", port));
    struct stream *s = malloc(sizeof *s);
    CHECK(s);
    *s = (struct stream){req, 0, n, probe};
    evhttp_send_reply_start(req, 200, "OK");
    part(conn, s);
}
static void origin(void) {
    struct event_base *base = event_base_new();
    struct evhttp *http = evhttp_new(base);
    CHECK(http && !evhttp_bind_socket(http, "127.0.0.1", 32757));
    evhttp_set_gencb(http, serve, NULL);
    event_base_dispatch(base);
    exit(1);
}
struct response {
    EVP_MD_CTX *hash;
    int bytes, probe, chunked, port;
};
static size_t receive(char *ptr, size_t width, size_t count, void *arg) {
    struct response *r = arg;
    size_t n = width * count;
    CHECK(n && r->bytes + n <= (size_t)size && EVP_DigestUpdate(r->hash, ptr, n));
    if (r->probe && !r->bytes)
        CHECK(write(ack, "!", 1) == 1);
    r->bytes += n;
    return n;
}
static size_t header(char *ptr, size_t width, size_t count, void *arg) {
    struct response *r = arg;
    size_t n = width * count;
    const char chunk[] = "Transfer-Encoding: chunked\r\n";
    if (n == sizeof chunk - 1 && !strncasecmp(ptr, chunk, n))
        r->chunked++;
    if (n > 15 && n < 32 && !strncasecmp(ptr, "X-Origin-Port: ", 15)) {
        char text[32] = {0};
        memcpy(text, ptr, n);
        CHECK(!r->port && sscanf(text + 15, "%d", &r->port) == 1 && r->port > 0 && r->port < 65536);
    }
    return n;
}
static ns transfer(CURL *c, EVP_MD_CTX *hash, int probe, int fresh) {
    char url[128];
    if (probe)
        strcpy(url, "http://127.0.0.1:32754/bytes/probe");
    else
        snprintf(url, sizeof url, "http://127.0.0.1:32754/bytes/%d", size);
    struct response r = {.hash = hash, .probe = probe};
    CHECK(EVP_DigestInit_ex(hash, EVP_sha256(), NULL));
    curl_easy_setopt(c, CURLOPT_URL, url);
    curl_easy_setopt(c, CURLOPT_PROXY, "");
    curl_easy_setopt(c, CURLOPT_HTTP_VERSION, CURL_HTTP_VERSION_1_1);
    curl_easy_setopt(c, CURLOPT_TIMEOUT, 15L);
    curl_easy_setopt(c, CURLOPT_NOSIGNAL, 1L);
    curl_easy_setopt(c, CURLOPT_WRITEFUNCTION, receive);
    curl_easy_setopt(c, CURLOPT_WRITEDATA, &r);
    curl_easy_setopt(c, CURLOPT_HEADERFUNCTION, header);
    curl_easy_setopt(c, CURLOPT_HEADERDATA, &r);
    ns t = now();
    CURLcode rc = curl_easy_perform(c);
    ns elapsed = now() - t;
    long status, connections;
    CHECK(!curl_easy_getinfo(c, CURLINFO_RESPONSE_CODE, &status) &&
          !curl_easy_getinfo(c, CURLINFO_NUM_CONNECTS, &connections));
    if (rc || status != 200 || r.bytes != size || !r.port || r.chunked != 1 || connections != fresh)
        fprintf(stderr, "curl=%s http=%ld bytes=%d port=%d chunked=%d new=%ld\n",
                curl_easy_strerror(rc), status, r.bytes, r.port, r.chunked, connections);
    CHECK(!rc && status == 200 && r.bytes == size && r.port && r.chunked == 1 &&
          connections == fresh);
    unsigned char actual[32];
    CHECK(EVP_DigestFinal_ex(hash, actual, NULL) && !memcmp(actual, digest, 32));
    atomic_fetch_add(&ports[r.port], 1);
    return elapsed;
}
static void *worker(void *arg) {
    long id = (long)arg;
    CURL *c = curl_easy_init();
    EVP_MD_CTX *hash = EVP_MD_CTX_new();
    CHECK(c && hash);
    transfer(c, hash, 0, 1);
    pthread_barrier_wait(&ready);
    pthread_barrier_wait(&go);
    for (int i = 0; i < requests; i++)
        samples[id * requests + i] = transfer(c, hash, 0, 0);
    curl_easy_cleanup(c);
    EVP_MD_CTX_free(hash);
    return NULL;
}
static void prepare(int n) {
    size = n;
    CHECK(EVP_Digest(body, size, digest, NULL, EVP_sha256(), NULL));
}
int main(int argc, char **argv) {
    for (unsigned i = 0; i < MAX_BODY; i++)
        body[i] = (i * 37 + (i >> 10) + (i >> 17) * 13) & 255;
    if (argc == 3 && !strcmp(argv[1], "origin")) {
        ack = atoi(argv[2]);
        origin();
    }
    init(argc, argv);
    upstream_cpu = cpu(argv[3]);
    CHECK(upstream_cpu != server_cpu);
    CHECK(!curl_global_init(CURL_GLOBAL_DEFAULT));
    int pipefd[2];
    CHECK(!pipe(pipefd));
    ack = pipefd[1];
    char fd[32], prefix[4096];
    snprintf(fd, sizeof fd, "%d", pipefd[0]);
    CHECK(getcwd(prefix, sizeof prefix - 10));
    strcat(prefix, "/target/");
    pid_t up = start(upstream_cpu, (char *[]){"target/load", "origin", fd, NULL});
    int sizes[] = {65536, 1048576, 4194304};
    for (int round = 0; round <= (!strcmp(argv[1], "bench") ? 2 : 0); round++)
        for (int k = 0; k < 3; k++)
            for (int peer = 0; peer < 2; peer++) {
                char *nginx[] = {"nginx",         "-p", prefix,   "-c",
                                 "../nginx.conf", "-e", "stderr", NULL};
                pid_t p = start(server_cpu, peer ? nginx : (char *[]){"target/server", NULL});
                prepare(65536);
                CURL *c = curl_easy_init();
                EVP_MD_CTX *hash = EVP_MD_CTX_new();
                transfer(c, hash, 1, 1);
                curl_easy_cleanup(c);
                EVP_MD_CTX_free(hash);
                for (int i = 0; i < 65536; i++)
                    ports[i] = 0;
                prepare(sizes[k]);
                requests = !round ? 1 : k == 0 ? 64 : k == 1 ? 8 : 4;
                struct counters measured = parallel(worker, p, up);
                long peak = memory(p, "VmHWM:");
                stop(p, peer ? "nginx" : "server");
                int distinct = 0;
                for (int i = 0; i < 65536; i++)
                    distinct += ports[i] > 0;
                CHECK(distinct > 0 && distinct <= CLIENTS);
                printf("%s round=%d bytes=%d sha256_ok=%d upstream_sockets=%d",
                       peer ? "nginx" : "hirsel", round, size, CLIENTS * (requests + 1), distinct);
                if (round) {
                    double rate = 1e9 * CLIENTS * requests / measured.wall;
                    printf(" req_s=%.1f MiB_s=%.1f peak_KiB=%ld", rate, rate * size / 1048576,
                           peak);
                    utilization(measured);
                    latency(samples, CLIENTS * requests);
                }
                puts("");
            }
    stop(up, "load");
    curl_global_cleanup();
}
