// ring 0.17.14, pregenerated x86-64 ELF entry points used by vaesclmulavx2.rs.
extern int aes_hw_set_encrypt_key_base(const Byte *, int, void *);
extern void gcm_init_vpclmulqdq_avx2(void *, const uint64_t *);
extern void gcm_ghash_vpclmulqdq_avx2_1(void *, const void *, const Byte *, size_t);
extern void aes_hw_ctr32_encrypt_blocks(const Byte *, Byte *, size_t, const void *, const Byte *);
typedef void Fused(const Byte *, Byte *, size_t, const void *, const Byte *, const void *, Byte *);
extern Fused aes_gcm_enc_update_vaes_avx2, aes_gcm_dec_update_vaes_avx2;

// RFC 9001 Appendix A.1, client initial header protection key for 8394c8f03e515708.
static const Byte packet_header_key[] =
    "\x9f\x50\x44\x9e\x04\xa0\xe8\x10\x28\x3a\x1e\x99\x33\xad\xed\xd2";

static void packet_fixture(Job *j) {
    CHECK(__builtin_cpu_supports("vaes") && __builtin_cpu_supports("vpclmulqdq") &&
          __builtin_cpu_supports("avx2") && __builtin_cpu_supports("aes"));
    CHECK(j->suite == 1 && j->size == 1200);
    // RFC 9001 Appendix A.1, client initial keys for 8394c8f03e515708.
    memcpy(j->key, "\x1f\x36\x96\x13\xdd\x76\xd5\x46\x77\x30\xef\xcb\xe3\xb1\xa2\x2d", 16);
    memcpy(j->iv, "\xfa\x04\x4b\x2f\x42\xa3\xfd\x3b\x46\xfb\x25\x5c", 12);
    j->input = buffer(1216 * j->count);
    j->wire = buffer(1232 * j->count);
    EVP_CIPHER_CTX *ctx = EVP_CIPHER_CTX_new(), *header = EVP_CIPHER_CTX_new();
    CHECK(ctx && EVP_EncryptInit_ex(ctx, EVP_aes_128_gcm(), NULL, j->key, NULL));
    CHECK(header && EVP_EncryptInit_ex(header, EVP_aes_128_ecb(), NULL, packet_header_key, NULL));
    for (size_t i = 0; i < j->count; i++) {
        Byte *src = j->input + 1216 * i, *dst = j->wire + 1232 * i, iv[12];
        pattern(src, 1216);
        nonce(iv, j->iv, i);
        memcpy(dst, src, 16);
        int n;
        CHECK(EVP_EncryptInit_ex(ctx, NULL, NULL, NULL, iv));
        CHECK(EVP_EncryptUpdate(ctx, NULL, &n, src, 16));
        CHECK(EVP_EncryptUpdate(ctx, dst + 16, &n, src + 16, 1200) && n == 1200);
        CHECK(EVP_EncryptFinal_ex(ctx, dst + 1216, &n) && !n);
        CHECK(EVP_CIPHER_CTX_ctrl(ctx, EVP_CTRL_AEAD_GET_TAG, 16, dst + 1216));
        // The packet number is the header's last four bytes, so the sample starts the payload.
        Byte mask[16];
        CHECK(EVP_EncryptUpdate(header, mask, &n, dst + 16, 16) && n == 16);
        dst[0] ^= mask[0] & 31;
        for (int k = 0; k < 4; k++)
            dst[12 + k] ^= mask[1 + k];
    }
    EVP_CIPHER_CTX_free(ctx);
    EVP_CIPHER_CTX_free(header);
    save("input", j->input, 1216 * j->count);
    save("wire", j->wire, 1232 * j->count);
}

// The work ring 0.17.14 does for one QUIC packet: find the key, build the nonce, hash the
// header, crypt the payload, finish the tag and compute the header protection mask.
typedef struct {
    _Alignas(32) Byte table[256];
    Byte expanded[256], header[256], iv[12];
} RingKey;

static inline void ring_mask(const RingKey *k, Byte *head, const Byte *sample) {
    Byte mask[16] = {0};
    aes_hw_ctr32_encrypt_blocks(mask, mask, 1, k->header, sample);
    head[0] ^= mask[0] & 31;
    for (int i = 0; i < 4; i++)
        head[12 + i] ^= mask[1 + i];
}

static inline void ring_begin(const RingKey *k, size_t seq, const Byte *head, Byte ctr[16],
                              Byte xi[16]) {
    nonce(ctr, k->iv, seq);
    memcpy(ctr + 12, "\0\0\0\2", 4);
    memset(xi, 0, 16);
    gcm_ghash_vpclmulqdq_avx2_1(xi, k->table, head, 16);
}

static inline void ring_tag(const RingKey *k, Byte ctr[16], Byte xi[16]) {
    uint64_t lengths[] = {htobe64(128), htobe64(9600)};
    gcm_ghash_vpclmulqdq_avx2_1(xi, k->table, (Byte *)lengths, 16);
    memcpy(ctr + 12, "\0\0\0\1", 4);
    aes_hw_ctr32_encrypt_blocks(xi, xi, 1, k->expanded, ctr);
}

static __attribute__((noinline)) void ring_seal(RingKey *const *keys, size_t id, size_t seq,
                                                const Byte *src, Byte *packet) {
    const RingKey *k = keys[id];
    Byte ctr[16], xi[16];
    ring_begin(k, seq, packet, ctr, xi);
    aes_gcm_enc_update_vaes_avx2(src, packet + 16, 1200, k->expanded, ctr, k->table, xi);
    ring_tag(k, ctr, xi);
    memcpy(packet + 1216, xi, 16);
    ring_mask(k, packet, packet + 16);
}

static __attribute__((noinline)) bool ring_open(RingKey *const *keys, size_t id, size_t seq,
                                                Byte *packet, Byte *dst) {
    const RingKey *k = keys[id];
    Byte ctr[16], xi[16];
    ring_mask(k, packet, packet + 16);
    ring_begin(k, seq, packet, ctr, xi);
    aes_gcm_dec_update_vaes_avx2(packet + 16, dst, 1200, k->expanded, ctr, k->table, xi);
    ring_tag(k, ctr, xi);
    return !CRYPTO_memcmp(xi, packet + 1216, 16);
}

static void ring_loop(Job *j) {
    static RingKey key;
    static RingKey *volatile keys[2] = {NULL, &key};
    Byte zero[16] = {0};
    uint64_t h[2];
    CHECK(!aes_hw_set_encrypt_key_base(j->key, 128, key.expanded));
    CHECK(!aes_hw_set_encrypt_key_base(packet_header_key, 128, key.header));
    aes_hw_ctr32_encrypt_blocks(zero, (Byte *)h, 1, key.expanded, zero);
    h[0] = be64toh(h[0]);
    h[1] = be64toh(h[1]);
    gcm_init_vpclmulqdq_avx2(key.table, h);
    memcpy(key.iv, j->iv, 12);
    bool seal = strstr(j->op, "seal") != NULL, into = strstr(j->op, "into") != NULL, ok = true;
    Byte *packets = buffer(j->count * 1232), *plain = into ? buffer(j->count * 1200) : NULL;
    for (size_t i = 0; i < j->count; i++) {
        const Byte *input = j->input + 1216 * i;
        if (!seal)
            memcpy(packets + 1232 * i, j->wire + 1232 * i, 1232);
        else if (into) {
            memcpy(packets + 1232 * i, input, 16);
            memcpy(plain + 1200 * i, input + 16, 1200);
        } else
            memcpy(packets + 1232 * i, input, 1216);
    }
    RingKey *const *table = (RingKey *const *)keys;
    start();
    for (size_t i = 0; i < j->count; i++) {
        Byte *packet = packets + 1232 * i, *body = into ? plain + 1200 * i : packet + 16;
        if (seal)
            ring_seal(table, 1, i, body, packet);
        else
            ok &= ring_open(table, 1, i, packet, body);
    }
    stop();
    CHECK(ok);
    if (seal)
        CHECK(!memcmp(packets, j->wire, 1232 * j->count));
    else
        for (size_t i = 0; i < j->count; i++) {
            const Byte *body = into ? plain + 1200 * i : packets + 1232 * i + 16;
            CHECK(!memcmp(packets + 1232 * i, j->input + 1216 * i, 16));
            CHECK(!memcmp(body, j->input + 1216 * i + 16, 1200));
        }
    free(packets);
    free(plain);
}
