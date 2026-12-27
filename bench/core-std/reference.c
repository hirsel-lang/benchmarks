#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <openssl/bn.h>
#include <openssl/core_names.h>
#include <openssl/err.h>
#include <openssl/evp.h>
#include <openssl/hmac.h>
#include <openssl/kdf.h>
#include <openssl/param_build.h>
#include <math.h>
#include <poll.h>
#include <openssl/ssl.h>
#include <openssl/x509.h>
#include <openssl/x509v3.h>
#include <sched.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/file.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

// Stable libzstd ABI also works on hosts with just the shared library.
typedef struct ZSTD_DCtx_s ZSTD_DCtx;
typedef struct {
    void *(*alloc)(void *, size_t);
    void (*release)(void *, void *);
    void *opaque;
} ZSTD_customMem;
extern ZSTD_DCtx *ZSTD_createDCtx(void);
extern ZSTD_DCtx *ZSTD_createDCtx_advanced(ZSTD_customMem);
extern size_t ZSTD_freeDCtx(ZSTD_DCtx *);
extern size_t ZSTD_compressBound(size_t);
extern size_t ZSTD_compress(void *, size_t, const void *, size_t, int);
extern size_t ZSTD_decompressDCtx(ZSTD_DCtx *, void *, size_t, const void *, size_t);
extern unsigned ZSTD_isError(size_t);
extern const char *ZSTD_versionString(void);

#define CHECK(expr)                                                                                \
    do {                                                                                           \
        if (!(expr)) {                                                                             \
            fprintf(stderr, "%s:%d: %s (%s)\n", __FILE__, __LINE__, #expr, strerror(errno));       \
            ERR_print_errors_fp(stderr);                                                           \
            exit(1);                                                                               \
        }                                                                                          \
    } while (0)
#include "measure.h"

typedef unsigned char Byte;
typedef struct {
    const char *op;
    int suite;
    size_t size, count, in_len, wire_len;
    bool tls, handshake, packet, serve;
    unsigned rsa;
    Byte *input, *wire, key[65], iv[12];
    EVP_PKEY *peer;
    X509 *leaf;
} Job;
static bool is(Job *j, const char *op) { return !strcmp(j->op, op); }
static Byte *buffer(size_t n) {
    Byte *p = calloc(n ? n : 1, 1);
    CHECK(p);
    return p;
}
static void save(const char *name, const void *p, size_t n) {
    FILE *f = fopen(name, "wb");
    CHECK(f && fwrite(p, 1, n, f) == n && !fclose(f));
}
static void pattern(Byte *p, size_t n) {
    for (size_t i = 0; i < n; i++)
        p[i] = (Byte)((i * 31 + 7) ^ (i >> 11));
}
static uint64_t started, allocations, at_start;
static bool counting;
static void *crypto_alloc(size_t n, const char *file, int line) {
    (void)file;
    (void)line;
    void *p = malloc(n);
    if (p && counting)
        allocations++;
    return p;
}
static void *crypto_resize(void *old, size_t n, const char *file, int line) {
    (void)file;
    (void)line;
    void *p = realloc(old, n);
    if (p && counting)
        allocations++;
    return p;
}
static void crypto_free(void *p, const char *file, int line) {
    (void)file;
    (void)line;
    free(p);
}
static void *zalloc(void *opaque, size_t n) {
    (void)opaque;
    return crypto_alloc(n, NULL, 0);
}
static void zfree(void *opaque, void *p) {
    (void)opaque;
    free(p);
}
static void start(void) {
    puts("READY");
    CHECK(getchar() == 'x');
    at_start = allocations;
    started = now(CLOCK_MONOTONIC);
}
static void stop(void) {
    uint64_t ns = now(CLOCK_MONOTONIC) - started, calls = allocations - at_start;
    puts("STOP");
    CHECK(getchar() == 'x');
    printf("DONE %" PRIu64 "\nALLOC %" PRIu64 "\n", ns, calls);
}
#include "../objstore/peer.h"

static void nonce(Byte out[12], const Byte iv[12], size_t seq) {
    memcpy(out, iv, 12);
    for (int k = 0; k < 8; k++)
        out[11 - k] ^= (Byte)(seq >> (k * 8));
}

static void record_loop(Job *j, bool setup) {
    const EVP_CIPHER *ciphers[] = {NULL, EVP_aes_128_gcm(), EVP_aes_256_gcm(),
                                   EVP_chacha20_poly1305()};
    size_t n = j->size < 16384 ? j->size : 16384, blocks = j->count * (j->size / n);
    CHECK(j->size % n == 0);
    size_t stride = n + 17;
    Byte aad[] = {23, 3, 3, stride >> 8, stride};
    if (setup) {
        pattern(j->key, 32);
        pattern(j->iv, 12);
        j->in_len = blocks * (n + 1);
        j->wire_len = blocks * stride;
        j->input = buffer(j->in_len);
        j->wire = buffer(j->wire_len);
        pattern(j->input, j->in_len);
        for (size_t k = n; k < j->in_len; k += n + 1)
            j->input[k] = 23;
        save("key", j->key, j->suite == 1 ? 16 : 32);
        save("iv", j->iv, 12);
    }
    bool seal = setup || is(j, "seal");
    Byte *dst = setup ? j->wire : buffer(j->wire_len);
    EVP_CIPHER_CTX *ctx = EVP_CIPHER_CTX_new();
    CHECK(ctx && EVP_CipherInit_ex(ctx, ciphers[j->suite], NULL, j->key, NULL, seal));
    if (!setup)
        start();
    for (size_t k = 0; k < blocks; ++k) {
        Byte iv[12];
        nonce(iv, j->iv, k);
        Byte *in = seal ? j->input + k * (n + 1) : j->wire + k * stride;
        Byte *out = dst + k * (seal ? stride : n + 1);
        int written, final;
        CHECK(EVP_CipherInit_ex(ctx, NULL, NULL, NULL, iv, seal));
        CHECK(EVP_CipherUpdate(ctx, NULL, &written, aad, sizeof(aad)));
        if (!seal)
            CHECK(EVP_CIPHER_CTX_ctrl(ctx, EVP_CTRL_AEAD_SET_TAG, 16, in + n + 1));
        CHECK(EVP_CipherUpdate(ctx, out, &written, in, n + 1));
        CHECK(EVP_CipherFinal_ex(ctx, out + written, &final) && written + final == (int)n + 1);
        if (seal)
            CHECK(EVP_CIPHER_CTX_ctrl(ctx, EVP_CTRL_AEAD_GET_TAG, 16, out + n + 1));
    }
    if (!setup) {
        stop();
        CHECK(!memcmp(dst, seal ? j->wire : j->input, seal ? j->wire_len : j->in_len));
        free(dst);
    }
    EVP_CIPHER_CTX_free(ctx);
}

static EVP_PKEY *generate(int type) {
    EVP_PKEY_CTX *ctx = EVP_PKEY_CTX_new_id(type, NULL);
    EVP_PKEY *key = NULL;
    CHECK(ctx && EVP_PKEY_keygen_init(ctx) > 0 && EVP_PKEY_keygen(ctx, &key) > 0);
    EVP_PKEY_CTX_free(ctx);
    return key;
}

static void agreement(EVP_PKEY *key, const Byte *pub, Byte *mac) {
    EVP_PKEY *peer = EVP_PKEY_new_raw_public_key(EVP_PKEY_X25519, NULL, pub, 32);
    EVP_PKEY_CTX *ctx = EVP_PKEY_CTX_new(key, NULL);
    Byte secret[32];
    size_t len = 32;
    CHECK(peer && ctx && EVP_PKEY_derive_init(ctx) > 0 && EVP_PKEY_derive_set_peer(ctx, peer) > 0);
    CHECK(EVP_PKEY_derive(ctx, secret, &len) > 0 && len == 32);
    CHECK(HMAC(EVP_sha256(), secret, 32, (const Byte *)"agreement", 9, mac, NULL));
    OPENSSL_cleanse(secret, sizeof(secret));
    EVP_PKEY_CTX_free(ctx);
    EVP_PKEY_free(peer);
}

static EVP_PKEY *generate_p256(void) {
    EVP_PKEY *key = EVP_PKEY_Q_keygen(NULL, NULL, "EC", "P-256");
    CHECK(key);
    return key;
}

static void agreement_p256(EVP_PKEY *key, const Byte *pub, Byte *mac) {
    OSSL_PARAM_BLD *bld = OSSL_PARAM_BLD_new();
    CHECK(bld && OSSL_PARAM_BLD_push_utf8_string(bld, OSSL_PKEY_PARAM_GROUP_NAME, "P-256", 0) &&
          OSSL_PARAM_BLD_push_octet_string(bld, OSSL_PKEY_PARAM_PUB_KEY, pub, 65));
    OSSL_PARAM *params = OSSL_PARAM_BLD_to_param(bld);
    EVP_PKEY_CTX *fctx = EVP_PKEY_CTX_new_from_name(NULL, "EC", NULL);
    EVP_PKEY *peer = NULL;
    CHECK(params && fctx && EVP_PKEY_fromdata_init(fctx) > 0 &&
          EVP_PKEY_fromdata(fctx, &peer, EVP_PKEY_PUBLIC_KEY, params) > 0);
    EVP_PKEY_CTX *ctx = EVP_PKEY_CTX_new(key, NULL);
    Byte secret[32];
    size_t len = 32;
    CHECK(peer && ctx && EVP_PKEY_derive_init(ctx) > 0 && EVP_PKEY_derive_set_peer(ctx, peer) > 0);
    CHECK(EVP_PKEY_derive(ctx, secret, &len) > 0 && len == 32);
    CHECK(HMAC(EVP_sha256(), secret, 32, (const Byte *)"agreement", 9, mac, NULL));
    OPENSSL_cleanse(secret, sizeof(secret));
    EVP_PKEY_CTX_free(ctx);
    EVP_PKEY_free(peer);
    EVP_PKEY_CTX_free(fctx);
    OSSL_PARAM_free(params);
    OSSL_PARAM_BLD_free(bld);
}

// A fresh key, and a self-signed localhost certificate that the serving rows' client trusts.
static void rsa_fixture(Job *j) {
    j->peer = EVP_PKEY_Q_keygen(NULL, NULL, "RSA", (size_t)j->rsa);
    PKCS8_PRIV_KEY_INFO *info = EVP_PKEY2PKCS8(j->peer);
    Byte *der = NULL;
    int n = i2d_PKCS8_PRIV_KEY_INFO(info, &der);
    CHECK(j->peer && info && n > 0);
    save("key", der, n);
    OPENSSL_clear_free(der, n);
    PKCS8_PRIV_KEY_INFO_free(info);
    if (!j->serve)
        return;
    X509 *leaf = j->leaf = X509_new();
    X509_NAME *name = X509_NAME_new();
    CHECK(leaf && name && X509_set_version(leaf, X509_VERSION_3));
    CHECK(X509_NAME_add_entry_by_txt(name, "CN", MBSTRING_ASC, (Byte *)"localhost", -1, -1, 0));
    CHECK(ASN1_INTEGER_set(X509_get_serialNumber(leaf), 1));
    CHECK(X509_gmtime_adj(X509_getm_notBefore(leaf), -3600));
    CHECK(X509_gmtime_adj(X509_getm_notAfter(leaf), 86400));
    CHECK(X509_set_subject_name(leaf, name) && X509_set_issuer_name(leaf, name));
    CHECK(X509_set_pubkey(leaf, j->peer));
    X509_EXTENSION *san = X509V3_EXT_conf_nid(NULL, NULL, NID_subject_alt_name, "DNS:localhost");
    CHECK(san && X509_add_ext(leaf, san, -1) && X509_sign(leaf, j->peer, EVP_sha256()));
    X509_EXTENSION_free(san);
    X509_NAME_free(name);
    der = NULL;
    n = i2d_X509(leaf, &der);
    CHECK(n > 0);
    save("leaf", der, n);
    OPENSSL_free(der);
}

static void rsa_sign(EVP_MD_CTX *ctx, Job *j, Byte *sig, size_t *n) {
    CHECK(EVP_DigestSignInit(ctx, NULL, EVP_sha256(), NULL, j->peer) == 1);
    CHECK(EVP_DigestSign(ctx, sig, n, j->input, j->size) == 1 && *n == j->rsa / 8);
}

static SSL_CTX *rsa_context(Job *j, bool server) {
    SSL_CTX *ctx = context(server, j->suite);
    CHECK(SSL_CTX_set1_sigalgs_list(ctx, "RSA-PSS+SHA256"));
    if (server)
        CHECK(SSL_CTX_use_certificate(ctx, j->leaf) == 1 &&
              SSL_CTX_use_PrivateKey(ctx, j->peer) == 1);
    else
        CHECK(X509_STORE_add_cert(SSL_CTX_get_cert_store(ctx), j->leaf));
    return ctx;
}

static void serve_once(SSL_CTX *ctx, int listener) {
    int fd = accept(listener, NULL, NULL);
    CHECK(fd >= 0);
    SSL *s = session(ctx, fd);
    CHECK(SSL_accept(s) == 1);
    SSL_free(s);
    close(fd);
}

static void connect_once(Job *j, SSL_CTX *ctx, struct sockaddr_in addr) {
    int fd = socket(AF_INET, SOCK_STREAM | SOCK_CLOEXEC, 0);
    CHECK(fd >= 0 && !connect(fd, (void *)&addr, sizeof(addr)));
    SSL *s = session(ctx, fd);
    CHECK(SSL_set_tlsext_host_name(s, "localhost") && SSL_set1_host(s, "localhost"));
    CHECK(SSL_connect(s) == 1 && SSL_get_verify_result(s) == X509_V_OK);
    negotiated(s, j->suite);
    int hash, kind;
    CHECK(SSL_get_peer_signature_nid(s, &hash) && hash == NID_sha256);
    CHECK(SSL_get_peer_signature_type_nid(s, &kind) && kind == EVP_PKEY_RSA_PSS);
    CHECK(EVP_PKEY_get_bits(X509_get0_pubkey(SSL_get0_peer_certificate(s))) == (int)j->rsa);
    Byte end;
    CHECK(SSL_read(s, &end, 1) <= 0);
    SSL_free(s);
    close(fd);
}

static void fixture(Job *j) {
    if (j->tls) {
        objects(j);
        return;
    }
    if (j->rsa)
        rsa_fixture(j);
    if (j->serve)
        return;
    if (is(j, "seal") || is(j, "open"))
        record_loop(j, true);
    else {
        j->in_len = j->size;
        j->input = buffer(j->size);
        pattern(j->input, j->size);
        if (is(j, "ed25519") || is(j, "ed25519-sign") || is(j, "x25519")) {
            bool ed = is(j, "ed25519") || is(j, "ed25519-sign");
            j->peer = generate(ed ? EVP_PKEY_ED25519 : EVP_PKEY_X25519);
            size_t len = 32;
            if (is(j, "ed25519-sign"))
                CHECK(EVP_PKEY_get_raw_private_key(j->peer, j->key, &len) && len == 32);
            else
                CHECK(EVP_PKEY_get_raw_public_key(j->peer, j->key, &len) && len == 32);
            save("key", j->key, len);
            if (ed) {
                EVP_MD_CTX *ctx = EVP_MD_CTX_new();
                j->wire = buffer(64);
                j->wire_len = 64;
                CHECK(ctx && EVP_DigestSignInit(ctx, NULL, NULL, NULL, j->peer));
                CHECK(EVP_DigestSign(ctx, j->wire, &j->wire_len, j->input, j->size));
                EVP_MD_CTX_free(ctx);
            }
        } else if (is(j, "p256-verify") || is(j, "p256-ecdh")) {
            j->peer = generate_p256();
            size_t len = 65;
            CHECK(EVP_PKEY_get_octet_string_param(j->peer, OSSL_PKEY_PARAM_PUB_KEY, j->key, 65,
                                                  &len) &&
                  len == 65);
            save("key", j->key, 65);
            if (is(j, "p256-verify")) {
                EVP_MD_CTX *ctx = EVP_MD_CTX_new();
                size_t slen = 0;
                CHECK(ctx && EVP_DigestSignInit(ctx, NULL, EVP_sha256(), NULL, j->peer) == 1);
                CHECK(EVP_DigestSign(ctx, NULL, &slen, j->input, j->size) == 1);
                j->wire = buffer(slen);
                j->wire_len = slen;
                CHECK(EVP_DigestSign(ctx, j->wire, &j->wire_len, j->input, j->size) == 1);
                EVP_MD_CTX_free(ctx);
            }
        } else if (is(j, "rsa2048-verify")) {
            j->peer = EVP_PKEY_Q_keygen(NULL, NULL, "RSA", (size_t)2048);
            CHECK(j->peer);
            BIGNUM *bn_n = NULL, *bn_e = NULL;
            CHECK(EVP_PKEY_get_bn_param(j->peer, OSSL_PKEY_PARAM_RSA_N, &bn_n) == 1 &&
                  EVP_PKEY_get_bn_param(j->peer, OSSL_PKEY_PARAM_RSA_E, &bn_e) == 1);
            Byte mod[256], exp[8];
            int nlen = BN_bn2binpad(bn_n, mod, 256);
            int elen = BN_bn2bin(bn_e, exp);
            CHECK(nlen == 256 && elen > 0 && elen <= 8);
            save("key", mod, 256);
            save("iv", exp, (size_t)elen);
            BN_free(bn_n);
            BN_free(bn_e);
            EVP_MD_CTX *ctx = EVP_MD_CTX_new();
            size_t slen = 0;
            CHECK(ctx && EVP_DigestSignInit(ctx, NULL, EVP_sha256(), NULL, j->peer) == 1);
            CHECK(EVP_DigestSign(ctx, NULL, &slen, j->input, j->size) == 1);
            j->wire = buffer(slen);
            j->wire_len = slen;
            CHECK(EVP_DigestSign(ctx, j->wire, &j->wire_len, j->input, j->size) == 1);
            EVP_MD_CTX_free(ctx);
        } else if (j->rsa) {
            EVP_MD_CTX *ctx = EVP_MD_CTX_new();
            j->wire_len = j->rsa / 8;
            j->wire = buffer(j->wire_len);
            CHECK(ctx);
            rsa_sign(ctx, j, j->wire, &j->wire_len);
            EVP_MD_CTX_free(ctx);
        } else if (is(j, "hmac-sha256")) {
            pattern(j->key, 32);
            save("key", j->key, 32);
            j->wire_len = j->count * 32;
            j->wire = buffer(j->wire_len);
            for (size_t i = 0; i < j->count; i++)
                CHECK(HMAC(EVP_sha256(), j->key, 32, j->input, j->size, j->wire + i * 32, NULL));
        } else if (is(j, "hkdf-sha256")) {
            pattern(j->key, 32);
            pattern(j->iv, 12);
            save("key", j->key, 32);
            save("iv", j->iv, 12);
            EVP_KDF *kdf = EVP_KDF_fetch(NULL, "HKDF", NULL);
            EVP_KDF_CTX *kctx = EVP_KDF_CTX_new(kdf);
            Byte okm[32];
            OSSL_PARAM params[] = {
                OSSL_PARAM_construct_utf8_string(OSSL_KDF_PARAM_DIGEST, "SHA256", 0),
                OSSL_PARAM_construct_octet_string(OSSL_KDF_PARAM_KEY, j->key, 32),
                OSSL_PARAM_construct_octet_string(OSSL_KDF_PARAM_SALT, j->iv, 12),
                OSSL_PARAM_construct_octet_string(OSSL_KDF_PARAM_INFO, j->input, j->size),
                OSSL_PARAM_construct_end(),
            };
            CHECK(kdf && kctx && EVP_KDF_derive(kctx, okm, 32, params) == 1);
            EVP_KDF_CTX_free(kctx);
            EVP_KDF_free(kdf);
            j->wire_len = 32;
            j->wire = buffer(32);
            CHECK(HMAC(EVP_sha256(), okm, 32, (const Byte *)"x", 1, j->wire, NULL));
            OPENSSL_cleanse(okm, sizeof(okm));
        } else if (is(j, "zstd")) {
            size_t bound = ZSTD_compressBound(j->size);
            j->wire = buffer(bound);
            j->wire_len = ZSTD_compress(j->wire, bound, j->input, j->size, 3);
            CHECK(!ZSTD_isError(j->wire_len));
        } else {
            CHECK(is(j, "sha1") || is(j, "sha256") || is(j, "sha384") || is(j, "sha512"));
            const EVP_MD *md = is(j, "sha1")     ? EVP_sha1()
                               : is(j, "sha256") ? EVP_sha256()
                               : is(j, "sha384") ? EVP_sha384()
                                                 : EVP_sha512();
            size_t len = EVP_MD_get_size(md);
            j->wire_len = j->count * len;
            j->wire = buffer(j->wire_len);
            for (size_t i = 0; i < j->count; i++)
                CHECK(EVP_Digest(j->input, j->size, j->wire + i * len, NULL, md, NULL));
        }
    }
    save("input", j->input, j->in_len);
    if (j->wire)
        save("wire", j->wire, j->wire_len);
}

static void reference(Job *j) {
    if (is(j, "seal") || is(j, "open"))
        record_loop(j, false);
    else if (j->serve) {
        SSL_CTX *ctx = rsa_context(j, true);
        struct sockaddr_in addr;
        int listener = listen_local(&addr);
        printf("PORT %u\n", ntohs(addr.sin_port));
        serve_once(ctx, listener);
        start();
        for (size_t i = 0; i < j->count; i++)
            serve_once(ctx, listener);
        stop();
        SSL_CTX_free(ctx);
        close(listener);
    } else if (j->rsa) {
        EVP_MD_CTX *ctx = EVP_MD_CTX_new();
        Byte sig[512];
        size_t n = sizeof(sig);
        CHECK(ctx);
        rsa_sign(ctx, j, sig, &n);
        start();
        for (size_t i = 0; i < j->count; i++) {
            n = sizeof(sig);
            rsa_sign(ctx, j, sig, &n);
        }
        stop();
        CHECK(!memcmp(sig, j->wire, n));
        EVP_MD_CTX_free(ctx);
    } else if (is(j, "ed25519")) {
        EVP_MD_CTX *ctx = EVP_MD_CTX_new();
        EVP_PKEY *key = EVP_PKEY_new_raw_public_key(EVP_PKEY_ED25519, NULL, j->key, 32);
        CHECK(ctx && key);
        // A one-shot EVP_DigestVerify finalizes the context, so each call needs a fresh init.
        j->wire[0] ^= 1;
        CHECK(EVP_DigestVerifyInit(ctx, NULL, NULL, NULL, key) == 1);
        CHECK(EVP_DigestVerify(ctx, j->wire, j->wire_len, j->input, j->size) == 0);
        j->wire[0] ^= 1;
        start();
        for (size_t i = 0; i < j->count; i++) {
            CHECK(EVP_DigestVerifyInit(ctx, NULL, NULL, NULL, key) == 1);
            CHECK(EVP_DigestVerify(ctx, j->wire, j->wire_len, j->input, j->size) == 1);
        }
        stop();
        EVP_PKEY_free(key);
        EVP_MD_CTX_free(ctx);
    } else if (is(j, "ed25519-sign")) {
        EVP_MD_CTX *ctx = EVP_MD_CTX_new();
        EVP_PKEY *key = EVP_PKEY_new_raw_private_key(EVP_PKEY_ED25519, NULL, j->key, 32);
        CHECK(ctx && key);
        Byte sig[64];
        size_t slen = 64;
        start();
        for (size_t i = 0; i < j->count; i++) {
            slen = 64;
            CHECK(EVP_DigestSignInit(ctx, NULL, NULL, NULL, key) == 1);
            CHECK(EVP_DigestSign(ctx, sig, &slen, j->input, j->size) == 1 && slen == 64);
        }
        stop();
        CHECK(!memcmp(sig, j->wire, 64));
        EVP_PKEY_free(key);
        EVP_MD_CTX_free(ctx);
    } else if (is(j, "p256-verify") || is(j, "rsa2048-verify")) {
        EVP_MD_CTX *ctx = EVP_MD_CTX_new();
        CHECK(ctx && j->peer);
        size_t flip = is(j, "p256-verify") ? j->wire_len - 1 : 0;
        j->wire[flip] ^= 1;
        CHECK(EVP_DigestVerifyInit(ctx, NULL, EVP_sha256(), NULL, j->peer) == 1);
        CHECK(EVP_DigestVerify(ctx, j->wire, j->wire_len, j->input, j->size) == 0);
        j->wire[flip] ^= 1;
        start();
        for (size_t i = 0; i < j->count; i++) {
            CHECK(EVP_DigestVerifyInit(ctx, NULL, EVP_sha256(), NULL, j->peer) == 1);
            CHECK(EVP_DigestVerify(ctx, j->wire, j->wire_len, j->input, j->size) == 1);
        }
        stop();
        EVP_MD_CTX_free(ctx);
    } else if (is(j, "x25519")) {
        Byte *proof = buffer(64 * j->count);
        start();
        for (size_t i = 0; i < j->count; ++i) {
            EVP_PKEY *key = generate(EVP_PKEY_X25519);
            size_t len = 32;
            CHECK(EVP_PKEY_get_raw_public_key(key, proof + 64 * i, &len) && len == 32);
            agreement(key, j->key, proof + 64 * i + 32);
            EVP_PKEY_free(key);
        }
        stop();
        printf("AGREE ");
        for (size_t i = 0; i < j->count * 64; i++)
            printf("%02x", proof[i]);
        puts("");
        free(proof);
    } else if (is(j, "p256-ecdh")) {
        Byte *proof = buffer(97 * j->count);
        start();
        for (size_t i = 0; i < j->count; ++i) {
            EVP_PKEY *key = generate_p256();
            size_t len = 65;
            CHECK(EVP_PKEY_get_octet_string_param(key, OSSL_PKEY_PARAM_PUB_KEY, proof + 97 * i, 65,
                                                  &len) &&
                  len == 65);
            agreement_p256(key, j->key, proof + 97 * i + 65);
            EVP_PKEY_free(key);
        }
        stop();
        printf("AGREE ");
        for (size_t i = 0; i < j->count * 97; i++)
            printf("%02x", proof[i]);
        puts("");
        free(proof);
    } else if (is(j, "hmac-sha256")) {
        EVP_MAC *mac = EVP_MAC_fetch(NULL, "HMAC", NULL);
        EVP_MAC_CTX *ctx = EVP_MAC_CTX_new(mac);
        OSSL_PARAM params[] = {
            OSSL_PARAM_construct_utf8_string(OSSL_MAC_PARAM_DIGEST, "SHA256", 0),
            OSSL_PARAM_construct_end(),
        };
        CHECK(mac && ctx && EVP_MAC_CTX_set_params(ctx, params) == 1);
        Byte *dst = buffer(j->wire_len);
        size_t outl = 32;
        start();
        for (size_t i = 0; i < j->count; i++) {
            CHECK(EVP_MAC_init(ctx, j->key, 32, NULL) == 1);
            CHECK(EVP_MAC_update(ctx, j->input, j->size) == 1);
            CHECK(EVP_MAC_final(ctx, dst + i * 32, &outl, 32) == 1 && outl == 32);
        }
        stop();
        CHECK(!memcmp(dst, j->wire, j->wire_len));
        EVP_MAC_CTX_free(ctx);
        EVP_MAC_free(mac);
        free(dst);
    } else if (is(j, "hkdf-sha256")) {
        EVP_KDF *kdf = EVP_KDF_fetch(NULL, "HKDF", NULL);
        EVP_KDF_CTX *kctx = EVP_KDF_CTX_new(kdf);
        OSSL_PARAM params[] = {
            OSSL_PARAM_construct_utf8_string(OSSL_KDF_PARAM_DIGEST, "SHA256", 0),
            OSSL_PARAM_construct_octet_string(OSSL_KDF_PARAM_KEY, j->key, 32),
            OSSL_PARAM_construct_octet_string(OSSL_KDF_PARAM_SALT, j->iv, 12),
            OSSL_PARAM_construct_octet_string(OSSL_KDF_PARAM_INFO, j->input, j->size),
            OSSL_PARAM_construct_end(),
        };
        Byte okm[32], check[32];
        CHECK(kdf && kctx);
        start();
        for (size_t i = 0; i < j->count; i++) {
            CHECK(EVP_KDF_derive(kctx, okm, 32, params) == 1);
        }
        stop();
        CHECK(HMAC(EVP_sha256(), okm, 32, (const Byte *)"x", 1, check, NULL));
        CHECK(!memcmp(check, j->wire, 32));
        OPENSSL_cleanse(okm, sizeof(okm));
        EVP_KDF_CTX_free(kctx);
        EVP_KDF_free(kdf);
    } else if (is(j, "zstd")) {
        Byte *dst = buffer(j->size);
        ZSTD_DCtx *ctx = counting ? ZSTD_createDCtx_advanced((ZSTD_customMem){zalloc, zfree, NULL})
                                  : ZSTD_createDCtx();
        CHECK(ctx);
        size_t decoded_bytes = 0;
        uint64_t edge_sum = 0;
        start();
        for (size_t i = 0; i < j->count; i++) {
            size_t got = ZSTD_decompressDCtx(ctx, dst, j->size, j->wire, j->wire_len);
            CHECK(got == j->size);
            decoded_bytes += got;
            if (got > 0) {
                edge_sum += (uint64_t)dst[0] + (uint64_t)dst[got - 1];
            }
        }
        stop();
        CHECK(decoded_bytes == j->size * j->count);
        if (j->size > 0) {
            CHECK(edge_sum == ((uint64_t)j->input[0] + (uint64_t)j->input[j->size - 1]) * j->count);
        }
        CHECK(!memcmp(dst, j->input, j->size));
        ZSTD_freeDCtx(ctx);
        free(dst);
    } else {
        const EVP_MD *md = is(j, "sha1")     ? EVP_sha1()
                           : is(j, "sha256") ? EVP_sha256()
                           : is(j, "sha384") ? EVP_sha384()
                                             : EVP_sha512();
        size_t len = EVP_MD_get_size(md);
        Byte *dst = buffer(j->wire_len);
        EVP_MD_CTX *ctx = EVP_MD_CTX_new();
        CHECK(ctx);
        start();
        for (size_t i = 0; i < j->count; i++) {
            CHECK(EVP_DigestInit_ex(ctx, md, NULL));
            CHECK(EVP_DigestUpdate(ctx, j->input, j->size));
            CHECK(EVP_DigestFinal_ex(ctx, dst + i * len, NULL));
        }
        stop();
        CHECK(!memcmp(dst, j->wire, j->wire_len));
        EVP_MD_CTX_free(ctx);
        free(dst);
    }
}

#include "ring.h"
static int client_cpu = 0, server_cpu = 1;
static bool smoke, strict, aes_tls, software;
static size_t wanted_size;
static int wanted_suite;
static double max_ratio;
static bool failed;
static unsigned selected;
static unsigned samples = 1;
static const char *filter = "all";

static void line(FILE *from, char *buf, size_t n) {
    CHECK(fgets(buf, n, from) && strchr(buf, '\n'));
}

static void check_agreement(Job *j, FILE *from) {
    bool p256 = is(j, "p256-ecdh");
    size_t pub_len = p256 ? 65 : 32;
    size_t row_len = pub_len + 32;
    size_t n = 2 * row_len * j->count;
    char *text = (char *)buffer(n + 8);
    line(from, text, n + 8);
    CHECK(!strncmp(text, "AGREE ", 6) && strlen(text) == n + 7);
    text[n + 6] = 0;
    long len;
    Byte *proof = OPENSSL_hexstr2buf(text + 6, &len);
    CHECK(proof && len == (long)n / 2);
    for (size_t i = 0; i < j->count; i++) {
        Byte mac[32];
        if (p256)
            agreement_p256(j->peer, proof + row_len * i, mac);
        else
            agreement(j->peer, proof + row_len * i, mac);
        CHECK(!memcmp(mac, proof + row_len * i + pub_len, 32));
    }
    OPENSSL_free(proof);
    free(text);
}

static uint64_t run(Job *j, const char *arm, unsigned sample) {
    bool direct = !strcmp(arm, "direct");
    int reply[2], go[2], listener = -1;
    struct sockaddr_in addr = {0};
    SSL_CTX *ctx = NULL;
    if (j->tls) {
        ctx = context(true, j->suite);
        listener = listen_local(&addr);
    } else if (j->serve)
        ctx = rsa_context(j, false);
    CHECK(!pipe(reply) && !pipe(go));
    const char *image = j->tls ? "./stream" : "./direct";
    pid_t pid = fork();
    CHECK(pid >= 0);
    if (!pid) {
        pin(client_cpu);
        close(reply[0]);
        close(go[1]);
        CHECK(dup2(reply[1], 1) == 1 && dup2(go[0], 0) == 0);
        close(reply[1]);
        close(go[0]);
        if (direct) {
            char suite[16], size[32], count[32], port[16];
            sprintf(suite, "%d", j->suite);
            sprintf(size, "%zu", j->size);
            sprintf(count, "%zu", j->count);
            sprintf(port, "%u", ntohs(addr.sin_port));
            if (j->tls)
                execl(image, image, j->op, suite, size, count, port, NULL);
            else
                execl(image, image, "live", j->op, suite, size, count, NULL);
            CHECK(0);
        }
        if (j->rsa && !strcmp(arm, "ring")) {
            char count[32];
            sprintf(count, "%zu", j->count);
            execl("./ring-rsa", "./ring-rsa", j->serve ? "serve" : "sign", count, NULL);
            CHECK(0);
        }
        if (j->tls)
            tls_client(j, addr);
        else if (j->packet)
            ring_loop(j);
        else
            reference(j);
        printf("RESULT %zu %zu 1 %d\n", j->count, j->size * j->count, j->suite);
        _exit(0);
    }
    close(reply[1]);
    close(go[0]);
    int gate = go[1];
    if (direct && !j->tls) {
        close(gate);
        gate = open("gate", O_RDWR | O_CLOEXEC | O_NOFOLLOW);
        CHECK(gate >= 0);
    }
    FILE *from = fdopen(reply[0], "r");
    CHECK(from);
    int fd = -1;
    SSL *s = NULL;
    Byte *rx = NULL;
    if (j->tls) {
        struct pollfd ready[] = {{listener, POLLIN, 0}, {reply[0], POLLIN, 0}};
        CHECK(poll(ready, 2, 30000) > 0 && (ready[0].revents & POLLIN));
        fd = accept(listener, NULL, NULL);
        CHECK(fd >= 0);
        close(listener);
        s = session(ctx, fd);
        rx = buffer(j->in_len);
        if (!j->handshake) {
            CHECK(SSL_accept(s) == 1);
            negotiated(s, j->suite);
            transfer(s, j, true, rx, j->input);
        }
    }
    char buf[256];
    if (j->serve) {
        unsigned short port;
        line(from, buf, sizeof(buf));
        CHECK(sscanf(buf, "PORT %hu", &port) == 1);
        addr = (struct sockaddr_in){AF_INET, htons(port), {htonl(INADDR_LOOPBACK)}, {0}};
        connect_once(j, ctx, addr);
    }
    line(from, buf, sizeof(buf));
    CHECK(!strcmp(buf, "READY\n"));
    Meter child = meter(pid, direct ? image : NULL, counting);
    Meter peer = {0};
    bool both = j->tls || j->serve;
    if (both)
        peer = meter(0, NULL, false);
    enable(&child);
    if (both)
        enable(&peer);
    uint64_t before = allocations;
    CHECK(write(gate, "x", 1) == 1);
    if (j->handshake)
        CHECK(SSL_accept(s) == 1);
    else if (j->tls)
        for (size_t i = 0; i < j->count; ++i)
            transfer(s, j, true, rx, j->input);
    else if (j->serve)
        for (size_t i = 0; i < j->count; ++i)
            connect_once(j, ctx, addr);
    if (both) {
        peer.alloc = allocations - before;
        disable(&peer);
    }
    if (j->tls)
        negotiated(s, j->suite);
    line(from, buf, sizeof(buf));
    CHECK(!strcmp(buf, "STOP\n"));
    disable(&child);
    CHECK(write(gate, "x", 1) == 1);
    uint64_t ns;
    line(from, buf, sizeof(buf));
    CHECK(sscanf(buf, "DONE %" SCNu64, &ns) == 1 && ns);
    if (!direct) {
        line(from, buf, sizeof(buf));
        CHECK(sscanf(buf, "ALLOC %" SCNu64, &child.alloc) == 1);
    }
    if (is(j, "x25519") || is(j, "p256-ecdh"))
        check_agreement(j, from);
    line(from, buf, sizeof(buf));
    char expected[128];
    sprintf(expected, "RESULT %zu %zu 1 %d\n", j->count, j->size * j->count, j->suite);
    CHECK(!strcmp(expected, buf) && fgetc(from) == EOF);
    int status;
    CHECK(waitpid(pid, &status, 0) == pid && WIFEXITED(status) && !WEXITSTATUS(status));
    fclose(from);
    close(gate);
    if (sample) {
        double units = j->handshake ? 1 : j->rsa ? j->count : j->size * j->count;
        if (j->serve) {
            Meter server = child;
            child = peer;
            peer = server;
        }
        printf("%s,%s,%s,%s,%zu,%zu,%u,%s,%" PRIu64 ",%" PRIu64 ",%.6f,%zu,%" PRIu64 ",%.6f,",
               counting ? "alloc" : "time", j->op,
               both        ? suites[j->suite]
               : j->packet ? "QUIC_AES_128_GCM_SHA256"
                           : suites[j->suite],
               arm, j->size, j->count, sample, both ? "TLS1.3" : "na", ns, child.cpu,
               child.ins / units, j->serve ? j->count : (size_t)j->tls, peer.cpu, peer.ins / units);
        printf("%.6f,%.6f,", child.ticks / units, peer.ticks / units);
        printf("%s,", j->packet  ? "vaes-vpclmul-host"
                      : software ? "openssl-software"
                                 : "native-default");
        if (counting)
            printf("%" PRIu64 ",%" PRIu64 "\n", child.alloc, peer.alloc);
        else
            puts("na,na");
    }
    if (j->packet && strict && counting)
        CHECK(child.alloc == 0);
    if (s) {
        SSL_free(s);
        close(fd);
        free(rx);
    }
    SSL_CTX_free(ctx);
    return ns;
}

static int order(const void *a, const void *b) {
    uint64_t x = *(const uint64_t *)a, y = *(const uint64_t *)b;
    return (x > y) - (x < y);
}
static void pair(const char *op, int suite, size_t size, size_t count) {
    bool tls = !strcmp(op, "get") || !strcmp(op, "put") || !strcmp(op, "handshake");
    bool packet = !strncmp(op, "packet-", 7);
    unsigned rsa = 0;
    bool serve = sscanf(op, "serve-rsa%u", &rsa) == 1;
    if (!serve && (sscanf(op, "rsa%u", &rsa) != 1 || !strstr(op, "-sign")))
        rsa = 0;
    if (strcmp(filter, "all") && strcmp(filter, op) &&
        strcmp(filter, tls      ? "objstore"
                       : packet ? "packet"
                       : rsa    ? "rsa"
                                : "core-std"))
        return;
    if ((wanted_size && wanted_size != size) || (wanted_suite && wanted_suite != suite))
        return;
    if (software && (packet || !suite))
        return;
    CHECK(!packet || !max_ratio);
    selected++;
    Job j = {.op = op,
             .suite = suite,
             .size = size,
             .count = count,
             .tls = tls,
             .handshake = !strcmp(op, "handshake"),
             .packet = packet,
             .serve = serve,
             .rsa = rsa};
    fprintf(stderr, "%s %s %zu x %zu\n", op, suites[suite], size, count);
    if (packet)
        packet_fixture(&j);
    else
        fixture(&j);
    // Later arms are controls. The first control sets the ceiling.
    const char *arms[] = {"direct", packet ? "ring" : strcmp(op, "zstd") ? "openssl" : "libzstd",
                          "ring"};
    unsigned n = rsa ? 3 : 2;
    uint64_t wall[3][101], *direct = wall[0], *peer = wall[1];
    for (unsigned i = smoke || counting ? 1 : 0; i <= samples; i++) {
        double load;
        CHECK(smoke || (getloadavg(&load, 1) == 1 && load < 28));
        for (unsigned k = 0; k < n; k++) {
            unsigned arm = (i + k + n - 1) % n;
            wall[arm][i] = run(&j, arms[arm], i);
        }
    }
    if ((max_ratio > 0 || (strict && packet)) && !counting) {
        qsort(direct + 1, samples, sizeof(*direct), order);
        qsort(peer + 1, samples, sizeof(*peer), order);
        unsigned mid = (samples + 1) / 2;
        double ceiling = strict ? peer[mid] + 30 * j.count : peer[mid] * max_ratio;
        if (direct[mid] > ceiling) {
            fprintf(stderr,
                    "%s: direct median %" PRIu64 " ns exceeds %.0f ns for %zu operation(s)\n", op,
                    direct[mid], ceiling, count);
            failed = true;
        }
    }
    EVP_PKEY_free(j.peer);
    X509_free(j.leaf);
    free(j.wire);
    free(j.input);
}

static unsigned number(const char *text) {
    char *end;
    unsigned long n = strtoul(text, &end, 10);
    CHECK(n && n <= UINT32_MAX && end != text && !*end);
    return n;
}
int main(int argc, char **argv) {
    setvbuf(stdout, NULL, _IONBF, 0);
    for (int i = 1; i < argc; ++i) {
        if (!strcmp(argv[i], "--smoke"))
            smoke = true;
        else if (!strcmp(argv[i], "--aes-tls"))
            aes_tls = true;
        else if (!strcmp(argv[i], "--alloc"))
            counting = true;
        else if (!strcmp(argv[i], "--strict-packet"))
            strict = true;
        else if (!strcmp(argv[i], "--only") && i + 1 < argc)
            filter = argv[++i];
        else if (!strcmp(argv[i], "--samples") && i + 1 < argc)
            samples = number(argv[++i]);
        else if (!strcmp(argv[i], "--bytes") && i + 1 < argc)
            wanted_size = number(argv[++i]);
        else if (!strcmp(argv[i], "--suite") && i + 1 < argc)
            wanted_suite = number(argv[++i]);
        else if (!strcmp(argv[i], "--openssl-software"))
            software = true;
        else if (!strcmp(argv[i], "--max-ratio") && i + 1 < argc) {
            char *end;
            max_ratio = strtod(argv[++i], &end);
            CHECK(max_ratio > 0 && isfinite(max_ratio) && !*end);
        } else if (!strcmp(argv[i], "--cores") && i + 1 < argc)
            CHECK(sscanf(argv[++i], "%d,%d", &client_cpu, &server_cpu) == 2);
        else
            CHECK(0);
    }
    CHECK(samples && samples <= 99 && samples % 2 && client_cpu != server_cpu);
    int cores[] = {client_cpu, server_cpu};
    for (int i = 0; i < 2; i++) {
        char file[128];
        snprintf(file, sizeof(file), "/sys/devices/system/cpu/cpu%d/topology/thread_siblings_list",
                 cores[i]);
        FILE *f = fopen(file, "r");
        int first;
        CHECK(f && fscanf(f, "%d", &first) == 1);
        fclose(f);
        cores[i] = first;
    }
    CHECK(cores[0] != cores[1]);
    CHECK(!strict || (!smoke && !strcmp(filter, "packet") && (counting || samples >= 5)));
    CHECK(wanted_suite >= 0 && wanted_suite <= 3);
    CHECK(!max_ratio || (!counting && !strict && !smoke && samples >= 5 && strcmp(filter, "all")));
    const char *mask = getenv("OPENSSL_ia32cap");
    CHECK(software ? mask && !strcmp(mask, "0:0") : !mask);
    if (aes_tls)
        fprintf(stderr,
                "EXCLUDED: TLS_CHACHA20_POLY1305_SHA256 handshake and streams (--aes-tls)\n");
    if (counting)
        CHECK(CRYPTO_set_mem_functions(crypto_alloc, crypto_resize, crypto_free));
    fprintf(stderr, "%s libzstd %s cores=%d,%d %s\n", OpenSSL_version(OPENSSL_VERSION),
            ZSTD_versionString(), client_cpu, server_cpu, OpenSSL_version(OPENSSL_CPU_INFO));
    int lock = open("live.lock", O_RDWR | O_CREAT | O_CLOEXEC, 0600);
    CHECK(lock >= 0 && !flock(lock, LOCK_EX | LOCK_NB));
    pin(server_cpu);
    struct stat st;
    CHECK(!mkfifo("gate", 0600) || errno == EEXIST);
    CHECK(!lstat("gate", &st) && S_ISFIFO(st.st_mode));
    puts("mode,op,suite,arm,bytes,iters,sample,protocol,wall_ns,client_cpu_ns,client_ins_per_unit,"
         "handshakes,server_cpu_ns,server_ins_per_unit,"
         "client_cycles_per_unit,server_cycles_per_unit,dispatch_pair,client_alloc,server_alloc");
    size_t sizes[] = {1200, 16384, 8388608};
    for (int suite = 1; suite <= 3; ++suite) {
        if (!aes_tls || suite != 3)
            pair("handshake", suite, 0, 1);
        for (int i = 0; i < 3; i++) {
            size_t n = sizes[i], count = smoke || counting ? 1 : i == 0 ? 128 : i == 1 ? 16 : 1;
            pair("seal", suite, n, count);
            pair("open", suite, n, count);
            if (!aes_tls || suite != 3) {
                pair("get", suite, n, count);
                pair("put", suite, n, count);
            }
        }
    }
    pair("sha1", 0, 65536, smoke ? 1 : 32);
    pair("sha256", 0, 65536, smoke ? 1 : 32);
    pair("sha384", 0, 65536, smoke ? 1 : 32);
    pair("sha512", 0, 65536, smoke ? 1 : 32);
    pair("hmac-sha256", 0, 65536, smoke ? 1 : 32);
    pair("hkdf-sha256", 0, 64, smoke ? 1 : 1024);
    pair("ed25519", 0, 64, smoke ? 1 : 16);
    pair("ed25519-sign", 0, 64, smoke ? 1 : 128);
    pair("x25519", 0, 32, smoke ? 1 : 16);
    pair("p256-verify", 0, 64, smoke ? 1 : 32);
    pair("p256-ecdh", 0, 32, smoke ? 1 : 16);
    pair("rsa2048-verify", 0, 64, smoke ? 1 : 128);
    pair("zstd", 0, 65536, smoke ? 1 : 32);
    const char *rsa[] = {"rsa2048-sign",  "serve-rsa2048", "rsa3072-sign",
                         "serve-rsa3072", "rsa4096-sign",  "serve-rsa4096"};
    for (int i = 0; i < 6; i++)
        pair(rsa[i], i % 2, i % 2 ? 0 : 64, smoke ? 1 : 64 >> i / 2);
    const char *modes[] = {"packet-seal", "packet-open", "packet-seal-into", "packet-open-into"};
    for (int i = 0; i < 4; i++) {
        pair(modes[i], 1, 1200, smoke ? 1 : 1024);
    }
    CHECK(selected > 0);
    return failed ? 1 : 0;
}
