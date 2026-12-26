#include <libwebsockets.h>

static int subscribers, connected;
static unsigned char message[LWS_PRE + 4096];
static size_t length;
static size_t assembling;
static unsigned sequence;
struct session {
    int publisher;
    unsigned sent;
};

static int hub(struct lws *wsi, enum lws_callback_reasons reason, void *user, void *in,
               size_t len) {
    struct session *s = user;
    switch (reason) {
    case LWS_CALLBACK_ESTABLISHED:
        s->publisher = connected++ == subscribers;
        break;
    case LWS_CALLBACK_RECEIVE:
        if (!s->publisher || !lws_frame_is_binary(wsi) || assembling + len > 4096)
            return -1;
        memcpy(message + LWS_PRE + assembling, in, len);
        assembling += len;
        if (lws_is_final_fragment(wsi) && !lws_remaining_packet_payload(wsi)) {
            length = assembling;
            assembling = 0;
            sequence++;
            lws_callback_on_writable_all_protocol(lws_get_context(wsi), lws_get_protocol(wsi));
        }
        break;
    case LWS_CALLBACK_SERVER_WRITEABLE:
        if (!s->publisher && s->sent != sequence) {
            if (lws_write(wsi, message + LWS_PRE, length, LWS_WRITE_BINARY) != (int)length)
                return -1;
            s->sent = sequence;
        }
        break;
    default:
        break;
    }
    return 0;
}
static const struct lws_protocols protocols[] = {{.name = "hirsel.17",
                                                  .callback = hub,
                                                  .per_session_data_size = sizeof(struct session),
                                                  .rx_buffer_size = 4096},
                                                 {0}};
int main(int argc, char **argv) {
    if (argc != 2)
        return 1;
    subscribers = atoi(argv[1]);
    lws_set_log_level(LLL_ERR | LLL_WARN, NULL);
    struct lws_context_creation_info info = {.port = 32755,
                                             .iface = "127.0.0.1",
                                             .protocols = protocols,
                                             .uid = -1,
                                             .gid = -1,
                                             .options = LWS_SERVER_OPTION_DISABLE_IPV6};
    struct lws_context *ctx = lws_create_context(&info);
    if (!ctx)
        return 1;
    while (lws_service(ctx, 0) >= 0) {
    }
    return 1;
}
