// client PORT PATH BYTES COUNT WARM: posts one body over one connection and checks every reply.
#include <arpa/inet.h>
#include <netinet/tcp.h>
#include <poll.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

static _Noreturn void die(const char *why) {
    perror(why);
    exit(1);
}

static int64_t now(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec * 1000000000ll + t.tv_nsec;
}

int main(int argc, char **argv) {
    if (argc != 6) return 2;
    size_t size = strtoull(argv[3], 0, 10), cap = size + 65536;
    long count = atol(argv[4]), warm = atol(argv[5]);
    int echo = !strcmp(argv[2], "/echo"), one = 1;
    char *out = malloc(cap), *in = malloc(cap), expect[64];
    int head = sprintf(out, "POST %s HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Type: application/octet-stream\r\n"
                       "Content-Length: %zu\r\n\r\n", argv[2], size);
    unsigned char *body = (unsigned char *)out + head;
    for (size_t i = 0; i < size; i++) body[i] = (i * 2654435761u) >> 23;
    int text = sprintf(expect, "%zu %u", size, body[size - 1]);
    const void *want = echo ? (void *)body : expect;
    size_t reply = echo ? size : (size_t)text, total = head + size;

    int s = socket(AF_INET, SOCK_STREAM | SOCK_NONBLOCK, 0);
    struct sockaddr_in to = {.sin_family = AF_INET, .sin_port = htons(atoi(argv[1]))};
    to.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    setsockopt(s, IPPROTO_TCP, TCP_NODELAY, &one, sizeof one);
    connect(s, (struct sockaddr *)&to, sizeof to);

    printf("{\"latencies_ns\":[");
    for (long n = -warm; n < count; n++) {
        size_t sent = 0, got = 0, start = 0;
        int64_t from = now();
        while (!start || got < start + reply) {
            struct pollfd p = {s, POLLIN | (sent < total ? POLLOUT : 0), 0};
            if (poll(&p, 1, 10000) != 1) die("no progress");
            if (sent < total && p.revents & POLLOUT) {
                ssize_t k = write(s, out + sent, total - sent);
                if (k < 0) die("write");
                sent += k;
            }
            if (p.revents & (POLLIN | POLLHUP | POLLERR)) {
                ssize_t k = read(s, in + got, cap - 1 - got);
                if (k <= 0) die("read");
                got += k;
                in[got] = 0;
                char *end = start ? 0 : strstr(in, "\r\n\r\n");
                if (end) {
                    start = end + 4 - in;
                    if (strncmp(in, "HTTP/1.1 200 ", 13)) {
                        fprintf(stderr, "%.*s\n", (int)(end - in), in);
                        return 1;
                    }
                }
            }
        }
        int64_t took = now() - from;
        if (got != start + reply || memcmp(in + start, want, reply)) {
            fprintf(stderr, "reply %ld differs\n", n);
            return 1;
        }
        if (n >= 0) printf("%s%lld", n ? "," : "", (long long)took);
    }
    printf("],\"bytes\":%zu,\"replies\":%ld}\n", size, count);
}
