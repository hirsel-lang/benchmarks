#include <ldns/ldns.h>
#include <poll.h>
#include <signal.h>
#include <unistd.h>
#include <arpa/inet.h>

static ldns_rr *answers[3];
static ldns_rdf *zone;

static uint8_t *answer(const uint8_t *data, size_t len, size_t *size) {
    ldns_pkt *pkt = NULL;
    uint8_t *out = NULL;
    if (ldns_wire2pkt(&pkt, data, len) != LDNS_STATUS_OK)
        return NULL;
    if (ldns_pkt_qdcount(pkt) != 1 || ldns_pkt_qr(pkt) ||
        ldns_pkt_get_opcode(pkt) != LDNS_PACKET_QUERY)
        goto done;
    ldns_rr *q = ldns_rr_list_rr(ldns_pkt_question(pkt), 0);
    if (ldns_rr_get_class(q) != LDNS_RR_CLASS_IN)
        goto done;
    ldns_pkt_set_qr(pkt, true);
    ldns_pkt_set_aa(pkt, true);
    if (ldns_dname_compare(ldns_rr_owner(q), zone))
        ldns_pkt_set_rcode(pkt, LDNS_RCODE_NXDOMAIN);
    else
        for (int i = 0; i < 3; i++)
            if (ldns_rr_get_type(q) == ldns_rr_get_type(answers[i]))
                ldns_pkt_push_rr(pkt, LDNS_SECTION_ANSWER, ldns_rr_clone(answers[i]));
    if (ldns_pkt2wire(&out, pkt, size) != LDNS_STATUS_OK)
        abort();
done:
    ldns_pkt_free(pkt);
    return out;
}
static int bound(int type) {
    int fd = socket(AF_INET, type, 0), one = 1;
    struct sockaddr_in addr = {
        .sin_family = AF_INET, .sin_port = htons(32753), .sin_addr.s_addr = htonl(INADDR_LOOPBACK)};
    if (type == SOCK_STREAM && setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one))
        abort();
    if (bind(fd, (void *)&addr, sizeof addr)) {
        perror("bind");
        exit(1);
    }
    return fd;
}
int main(void) {
    signal(SIGPIPE, SIG_IGN);
    const char *rrs[] = {"bench.test. 60 IN A 192.0.2.1", "bench.test. 60 IN AAAA 2001:db8::1",
                         "bench.test. 60 IN TXT \"benchmark\""};
    zone = ldns_dname_new_frm_str("bench.test.");
    for (int i = 0; i < 3; i++)
        if (ldns_rr_new_frm_str(&answers[i], rrs[i], 0, NULL, NULL) != LDNS_STATUS_OK)
            abort();
    int udp = bound(SOCK_DGRAM), tcp = bound(SOCK_STREAM);
    if (listen(tcp, 64))
        return 1;
    struct pollfd fds[] = {{udp, POLLIN, 0}, {tcp, POLLIN, 0}, {-1, POLLIN, 0}};
    for (;;) {
        if (poll(fds, 3, -1) < 0)
            return 1;
        size_t size = 0;
        if (fds[0].revents) {
            struct sockaddr_in src;
            socklen_t slen = sizeof src;
            uint8_t buf[1536];
            ssize_t n = recvfrom(udp, buf, sizeof buf, 0, (void *)&src, &slen);
            if (n < 0)
                return 1;
            uint8_t *out = answer(buf, n, &size);
            if (out && sendto(udp, out, size, 0, (void *)&src, slen) != (ssize_t)size)
                return 1;
            free(out);
        }
        if (fds[2].revents) {
            int fd = fds[2].fd;
            size_t len;
            uint8_t *data = ldns_tcp_read_wire(fd, &len);
            uint8_t *out = data ? answer(data, len, &size) : NULL;
            if (out) {
                ldns_buffer *b = ldns_buffer_new(size);
                ldns_buffer_write(b, out, size);
                if (ldns_tcp_send_query(b, fd, NULL, 0) < 0)
                    return 1;
                ldns_buffer_free(b);
            } else {
                close(fd);
                fds[2].fd = -1;
            }
            free(data);
            free(out);
        }
        if (fds[1].revents && fds[2].fd == -1)
            fds[2].fd = accept(tcp, NULL, NULL);
    }
}
