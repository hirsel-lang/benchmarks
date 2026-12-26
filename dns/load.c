#define CLIENTS 16
#include "../resp-kv/driver.h"
#include <ldns/ldns.h>

#define COUNT 8192
static int queries;
static ns samples[CLIENTS * COUNT];

struct fixture {
    const char *name;
    int type;
    const char *hex;
    uint8_t *request, reply[128];
    size_t qlen, rlen;
};
static struct fixture cases[] = {
    {.name = "bench.test.",
     .type = 1,
     .hex = "0000850000010001000000000562656e636804746573740000010001c00c000100010000003c0004c00002"
            "01"},
    {.name = "bench.test.",
     .type = 28,
     .hex = "0000850000010001000000000562656e6368047465737400001c0001c00c001c00010000003c001020010d"
            "b8000000000000000000000001"},
    {.name = "bench.test.",
     .type = 16,
     .hex = "0000850000010001000000000562656e636804746573740000100001c00c001000010000003c000a096265"
            "6e63686d61726b"},
    {.name = "absent.test.",
     .type = 1,
     .hex = "00008503000100000000000006616273656e7404746573740000010001"}};
static void fixtures(void) {
    for (int i = 0; i < 4; i++) {
        struct fixture *f = cases + i;
        ldns_pkt *q;
        CHECK(ldns_pkt_query_new_frm_str(&q, f->name, f->type, LDNS_RR_CLASS_IN, LDNS_RD) ==
              LDNS_STATUS_OK);
        ldns_pkt_set_id(q, 0);
        CHECK(ldns_pkt2wire(&f->request, q, &f->qlen) == LDNS_STATUS_OK);
        ldns_pkt_free(q);
        f->rlen = strlen(f->hex) / 2;
        for (size_t j = 0; j < f->rlen; j++)
            CHECK(sscanf(f->hex + 2 * j, "%2hhx", f->reply + j) == 1);
    }
}
static void tcp(void) {
    int fd = dial(32753, SOCK_STREAM);
    for (int i = 0; i < 4; i++) {
        struct fixture *f = cases + i;
        ldns_buffer *q = ldns_buffer_new(f->qlen);
        ldns_buffer_write(q, f->request, f->qlen);
        CHECK(ldns_tcp_send_query(q, fd, NULL, 0) > 0);
        size_t n;
        uint8_t *r = ldns_tcp_read_wire(fd, &n);
        CHECK(r && n == f->rlen && !memcmp(r, f->reply, n));
        ldns_buffer_free(q);
        free(r);
    }
    close(fd);
}
static void *worker(void *arg) {
    long id = (long)arg;
    int fd = dial(32753, SOCK_DGRAM);
    uint8_t request[128], reply[128], got[129];
    pthread_barrier_wait(&ready);
    pthread_barrier_wait(&go);
    for (int i = 0; i < queries; i++) {
        struct fixture *f = cases + (i + id) % 4;
        memcpy(request, f->request, f->qlen);
        memcpy(reply, f->reply, f->rlen);
        uint16_t tag = htons((id * 4051 + i) & 65535);
        memcpy(request, &tag, 2);
        memcpy(reply, &tag, 2);
        ns t = now();
        CHECK(send(fd, request, f->qlen, 0) == (ssize_t)f->qlen);
        ssize_t n = recv(fd, got, sizeof got, 0);
        samples[id * queries + i] = now() - t;
        CHECK(n == (ssize_t)f->rlen && !memcmp(got, reply, n));
    }
    close(fd);
    return NULL;
}
int main(int argc, char **argv) {
    init(argc, argv);
    fixtures();
    for (int round = 0; round <= (!strcmp(argv[1], "bench") ? 2 : 0); round++)
        for (int peer = 0; peer < 2; peer++) {
            pid_t p = start(server_cpu, (char *[]){peer ? "target/peer" : "target/server", NULL});
            tcp();
            queries = round ? COUNT : 64;
            struct counters measured = parallel(worker, p, 0);
            stop(p, peer ? "peer" : "server");
            printf("%s round=%d tcp=4 udp=%d", peer ? "ldns" : "hirsel", round, CLIENTS * queries);
            if (round) {
                printf(" qps=%.0f", 1e9 * CLIENTS * queries / measured.wall);
                utilization(measured);
                latency(samples, CLIENTS * queries);
            }
            puts("");
        }
}
