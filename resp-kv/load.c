#define CLIENTS 16
#include "driver.h"
#include <hiredis/hiredis.h>

#define OPS 8192
static ns samples[CLIENTS * OPS];
static int depth, ops;
static int open_client(void) {
    redisContext *c = redisConnect("127.0.0.1", 32756);
    CHECK(c && !c->err);
    redisReply *r = redisCommand(c, "HELLO 3");
    CHECK(r && r->type == REDIS_REPLY_MAP && !(r->elements % 2));
    int proto = 0;
    for (size_t i = 0; i < r->elements; i += 2)
        if (r->element[i]->str && !strcmp(r->element[i]->str, "proto"))
            proto +=
                r->element[i + 1]->type == REDIS_REPLY_INTEGER && r->element[i + 1]->integer == 3;
    CHECK(proto == 1);
    freeReplyObject(r);
    int fd = redisFreeKeepFd(c);
    struct timeval timeout = {.tv_sec = 5};
    CHECK(!setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &timeout, sizeof timeout));
    return fd;
}
static void verify(void) {
    int a = open_client(), b = open_client();
    const char set[] = "*3\r\n$3\r\nSET\r\n$1\r\nx\r\n$4\r\na\0\r\n\r\n";
    for (size_t i = 0; i < sizeof set - 1; i++)
        send_all(a, set + i, 1);
    expect(a, "+OK\r\n", 5);
    const char query[] =
        "*4\r\n$4\r\nMGET\r\n$1\r\nx\r\n$1\r\ny\r\n$1\r\nx\r\n*2\r\n$4\r\nINCR\r\n$1\r\nx\r\n";
    const char reply[] = "*3\r\n$4\r\na\0\r\n\r\n_\r\n$4\r\na\0\r\n\r\n-ERR value is not an "
                         "integer or out of range\r\n";
    send_all(b, query, sizeof query - 1);
    expect(b, reply, sizeof reply - 1);
    char data[16384], wire[16640];
    for (size_t i = 0; i < sizeof data; i++)
        data[i] = (i * 73 + 19) & 255;
    for (int n = 0; n <= (int)sizeof data; n = n ? 2 * n : 1) {
        int head = sprintf(wire, "*3\r\n$3\r\nSET\r\n$1\r\nx\r\n$%d\r\n", n);
        memcpy(wire + head, data, n);
        memcpy(wire + head + n, "\r\n", 2);
        send_all(a, wire, head + n + 2);
        expect(a, "+OK\r\n", 5);
        const char get[] = "*2\r\n$3\r\nget\r\n$1\r\nx\r\n";
        send_all(b, get, sizeof get - 1);
        int prefix = sprintf(wire, "$%d\r\n", n);
        expect(b, wire, prefix);
        for (int i = 0; i < n; i += 4096)
            expect(b, data + i, n - i > 4096 ? 4096 : n - i);
        expect(b, "\r\n", 2);
    }
    close(a);
    close(b);
}
static void *worker(void *arg) {
    long id = (long)arg;
    int fd = open_client();
    char req[5][128], expected[5][128];
    const char *cmd[] = {"PING", "SET", "GET", "MGET", "INCR"};
    for (int i = 0; i < 5; i++) {
        char *s = req[i];
        s += sprintf(s, "*%d\r\n$%zu\r\n%s\r\n",
                     i == 0             ? 1
                     : i == 1 || i == 3 ? 3
                                        : 2,
                     strlen(cmd[i]), cmd[i]);
        if (i)
            s += sprintf(s, "$3\r\n%c%02ld\r\n", i == 4 ? 'c' : 'k', id);
        if (i == 1)
            sprintf(s, "$7\r\nvalue%02ld\r\n", id);
        if (i == 3)
            sprintf(s, "$4\r\nmiss\r\n");
    }
    strcpy(expected[0], "+PONG\r\n");
    strcpy(expected[1], "+OK\r\n");
    sprintf(expected[2], "$7\r\nvalue%02ld\r\n", id);
    sprintf(expected[3], "*2\r\n$7\r\nvalue%02ld\r\n_\r\n", id);
    char reset[128];
    int len = sprintf(reset, "*3\r\n$3\r\nSET\r\n$3\r\nc%02ld\r\n$1\r\n0\r\n", id);
    send_all(fd, reset, len);
    expect(fd, "+OK\r\n", 5);
    pthread_barrier_wait(&ready);
    pthread_barrier_wait(&go);
    int counter = 0;
    for (int i = 0; i < ops; i += depth) {
        char wire[2048], reply[2048];
        size_t in = 0, out = 0;
        for (int j = 0; j < depth; j++) {
            int k = (i + j) % 5;
            if (k == 4)
                sprintf(expected[4], ":%d\r\n", ++counter);
            size_t n = strlen(req[k]), m = strlen(expected[k]);
            memcpy(wire + in, req[k], n);
            in += n;
            memcpy(reply + out, expected[k], m);
            out += m;
        }
        ns t = now();
        send_all(fd, wire, in);
        expect(fd, reply, out);
        samples[(id * ops + i) / depth] = now() - t;
    }
    close(fd);
    return NULL;
}
int main(int argc, char **argv) {
    init(argc, argv);
    for (int d = 1; d <= 16; d *= 16)
        for (int round = 0; round <= (!strcmp(argv[1], "bench") ? 2 : 0); round++)
            for (int peer = 0; peer < 2; peer++) {
                char *redis[] = {
                    "redis-server", "--bind",    "127.0.0.1",        "--port", "32756",
                    "--save",       "",          "--appendonly",     "no",     "--loglevel",
                    "warning",      "--logfile", "target/redis.log", NULL};
                pid_t p = start(server_cpu, peer ? redis : (char *[]){"target/server", NULL});
                verify();
                depth = d;
                ops = round ? OPS : 160;
                struct counters measured = parallel(worker, p, 0);
                long peak = memory(p, "VmHWM:");
                stop(p, peer ? "redis-server" : "server");
                printf("%s P=%d round=%d verified=%d", peer ? "redis" : "hirsel", d, round,
                       CLIENTS * ops);
                if (round) {
                    printf(" ops_s=%.0f peak_KiB=%ld", 1e9 * CLIENTS * ops / measured.wall, peak);
                    utilization(measured);
                    latency(samples, CLIENTS * ops / depth);
                }
                puts("");
            }
}
