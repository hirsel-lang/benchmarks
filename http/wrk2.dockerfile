# wrk2 crashes at start when a newer compiler builds its LuaJIT.
FROM buildpack-deps:24.04
ARG WRK2_REPOSITORY
ARG WRK2_COMMIT
RUN git init -q /wrk2 && cd /wrk2 \
    && git fetch -q --depth 1 "$WRK2_REPOSITORY" "$WRK2_COMMIT" \
    && git checkout -q FETCH_HEAD \
    && make -j4 >/dev/null
ENTRYPOINT ["/wrk2/wrk"]
