FROM hirsel:local AS builder

WORKDIR /app
COPY hirsel.hdata hirsel.lock ./
COPY src ./src

RUN hirsel build . --frozen --release \
    --grant Stdin --grant Stdout -o benchmark

FROM debian:13-slim AS runner

WORKDIR /app
COPY --from=builder /app/benchmark ./benchmark

ENTRYPOINT ["./benchmark"]
