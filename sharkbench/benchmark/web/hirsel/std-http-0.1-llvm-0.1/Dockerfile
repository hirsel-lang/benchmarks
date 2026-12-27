FROM hirsel:local AS builder

WORKDIR /app
COPY hirsel.hdata hirsel.lock ./
COPY src ./src

RUN hirsel build . --frozen --release \
    --grant Clock --grant Tasks --grant Stderr \
    --grant 'Net=Listen 0.0.0.0/0 5001-5001;Connect 127.0.0.1/32 5002-5002' \
    -o benchmark

FROM debian:13-slim AS runner

WORKDIR /app
COPY --from=builder /app/benchmark ./benchmark

EXPOSE 5001
ENTRYPOINT ["./benchmark"]
