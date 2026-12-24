# h2load with HTTP/3, from pinned sources, on the image's own OpenSSL.
FROM buildpack-deps:26.04
ARG NGHTTP3_REPOSITORY
ARG NGHTTP3_COMMIT
ARG NGTCP2_REPOSITORY
ARG NGTCP2_COMMIT
ARG NGHTTP2_REPOSITORY
ARG NGHTTP2_COMMIT
RUN apt-get update -q && apt-get install -q -y --no-install-recommends libev-dev libc-ares-dev >/dev/null
RUN fetch() { git init -q "$1" && cd "$1" && git fetch -q --depth 1 "$2" "$3" \
        && git checkout -q FETCH_HEAD && git submodule -q update --init --depth 1 $4 \
        && autoreconf -i >/dev/null 2>&1; } \
    && export PKG_CONFIG_PATH=/usr/local/lib/pkgconfig \
    && (fetch /nghttp3 "$NGHTTP3_REPOSITORY" "$NGHTTP3_COMMIT" lib/sfparse \
        && ./configure -q --enable-lib-only && make -s -j4 install) >/dev/null \
    && (fetch /ngtcp2 "$NGTCP2_REPOSITORY" "$NGTCP2_COMMIT" "" \
        && ./configure -q --enable-lib-only --with-openssl && make -s -j4 install) >/dev/null \
    && (fetch /nghttp2 "$NGHTTP2_REPOSITORY" "$NGHTTP2_COMMIT" third-party/urlparse \
        && ./configure -q --enable-app --enable-http3 --disable-examples --disable-hpack-tools \
        && make -s -j4 install) >/dev/null \
    && ldconfig && h2load --version
ENTRYPOINT ["h2load"]
