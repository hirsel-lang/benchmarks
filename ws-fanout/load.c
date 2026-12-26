#include "../resp-kv/driver.h"
#include <curl/curl.h>
#include <sys/epoll.h>

#define MAX 10000
#define ROUNDS 20
#define SIZE 128
struct client {
    CURL *session;
    int protocol, delivered;
    size_t partial;
    unsigned char data[SIZE];
};
static struct client clients[MAX + 1];
static ns samples[MAX * (ROUNDS + 1)];
static struct curl_slist *headers;

static size_t header(char *ptr, size_t size, size_t n, void *ctx) {
    struct client *c = ctx;
    const char expected[] = "Sec-WebSocket-Protocol: hirsel.17\r\n";
    if (size * n == sizeof expected - 1 && !strncasecmp(ptr, expected, 24) &&
        !memcmp(ptr + 24, expected + 24, sizeof expected - 25))
        c->protocol++;
    return size * n;
}
static void connect_ws(int ep, int i) {
    struct client *c = clients + i;
    *c = (struct client){.session = curl_easy_init()};
    CURL *h = c->session;
    CHECK(h);
    curl_easy_setopt(h, CURLOPT_URL, "ws://127.0.0.1:32755/hirsel");
    curl_easy_setopt(h, CURLOPT_PROXY, "");
    curl_easy_setopt(h, CURLOPT_HTTPHEADER, headers);
    curl_easy_setopt(h, CURLOPT_HEADERFUNCTION, header);
    curl_easy_setopt(h, CURLOPT_HEADERDATA, c);
    curl_easy_setopt(h, CURLOPT_CONNECT_ONLY, 2L);
    curl_easy_setopt(h, CURLOPT_TIMEOUT, 10L);
    CURLcode code = curl_easy_perform(h);
    if (code)
        fprintf(stderr, "handshake %d: %s\n", i, curl_easy_strerror(code));
    long status;
    CHECK(!code && !curl_easy_getinfo(h, CURLINFO_RESPONSE_CODE, &status) && status == 101 &&
          c->protocol == 1);
    curl_socket_t fd;
    CHECK(!curl_easy_getinfo(h, CURLINFO_ACTIVESOCKET, &fd));
    struct epoll_event event = {.events = EPOLLIN, .data.u32 = i};
    CHECK(!epoll_ctl(ep, EPOLL_CTL_ADD, fd, &event));
}
static void broadcast(int ep, int n, int iteration) {
    unsigned char payload[SIZE];
    for (int i = 0; i < SIZE; i++)
        payload[i] = (i * 37 + iteration * 19) & 255;
    size_t sent;
    ns t = now();
    CHECK(curl_ws_send(clients[n].session, payload, sizeof payload, &sent, 0, CURLWS_BINARY) ==
              CURLE_OK &&
          sent == SIZE);
    int left = n;
    while (left) {
        struct epoll_event events[256];
        int ready = epoll_wait(ep, events, 256, 5000);
        CHECK(ready > 0);
        for (int i = 0; i < ready; i++) {
            int id = events[i].data.u32;
            struct client *c = clients + id;
            if (id >= n || c->delivered != iteration)
                fprintf(stderr,
                        "unexpected client=%d events=%x iteration=%d left=%d delivered=%d\n", id,
                        events[i].events, iteration, left, c->delivered);
            CHECK(id < n && c->delivered == iteration);
            size_t got;
            const struct curl_ws_frame *frame;
            CURLcode rc =
                curl_ws_recv(c->session, c->data + c->partial, SIZE - c->partial, &got, &frame);
            if (rc == CURLE_AGAIN)
                continue;
            CHECK(!rc && frame && frame->flags == CURLWS_BINARY &&
                  frame->offset == (curl_off_t)c->partial);
            c->partial += got;
            CHECK(c->partial + frame->bytesleft == SIZE);
            if (frame->bytesleft)
                continue;
            CHECK(!memcmp(c->data, payload, SIZE));
            samples[iteration * n + id] = now() - t;
            c->partial = 0;
            c->delivered++;
            left--;
        }
    }
}
int main(int argc, char **argv) {
    init(argc, argv);
    struct rlimit lim;
    CHECK(!getrlimit(RLIMIT_NOFILE, &lim));
    lim.rlim_cur = lim.rlim_max < 65536 ? lim.rlim_max : 65536;
    CHECK(!setrlimit(RLIMIT_NOFILE, &lim) && lim.rlim_cur >= 256);
    int max = (lim.rlim_cur - 32) / 3 - 1;
    if (max > MAX)
        max = MAX;
    CHECK(!curl_global_init(CURL_GLOBAL_DEFAULT));
    headers = curl_slist_append(NULL, "Sec-WebSocket-Protocol: hirsel.17");
    for (int round = 0; round <= (!strcmp(argv[1], "bench") ? 2 : 0); round++)
        for (int peer = 0; peer < 2; peer++) {
            int n = round ? max : 64, messages = round ? ROUNDS : 3;
            char count[16];
            snprintf(count, sizeof count, "%d", n);
            pid_t p =
                start(server_cpu, (char *[]){peer ? "target/peer" : "target/server", count, NULL});
            long base = memory(p, "VmRSS:");
            int ep = epoll_create1(EPOLL_CLOEXEC);
            CHECK(ep >= 0);
            ns t = now();
            for (int i = 0; i < n; i++)
                connect_ws(ep, i);
            ns ramp = now() - t;
            connect_ws(ep, n);
            broadcast(ep, n, 0);
            struct counters before = snapshot(p, 0);
            for (int i = 1; i <= messages; i++)
                broadcast(ep, n, i);
            struct counters measured = delta(before, snapshot(p, 0));
            struct epoll_event extra;
            CHECK(epoll_wait(ep, &extra, 1, 10) == 0);
            long rss = memory(p, "VmRSS:");
            stop(p, peer ? "peer" : "server");
            close(ep);
            for (int i = 0; i <= n; i++)
                curl_easy_cleanup(clients[i].session);
            printf("%s round=%d subscribers=%d warm_delivered=%d delivered=%d",
                   peer ? "libwebsockets" : "hirsel", round, n, n, n * messages);
            if (round) {
                printf(" ramp_s=%.0f base_KiB=%ld rss_KiB=%ld KiB_conn=%.3f", 1e9 * n / ramp, base,
                       rss, (double)rss / (n + 1));
                utilization(measured);
                latency(samples + n, n * messages);
                qsort(samples, n, sizeof(ns), compare);
                printf(" first_wave_p99_us=%.2f", samples[(99 * n - 1) / 100] / 1e3);
            }
            puts("");
        }
    curl_slist_free_all(headers);
    curl_global_cleanup();
}
