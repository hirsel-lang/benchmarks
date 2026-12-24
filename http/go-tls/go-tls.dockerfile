FROM golang:1.24.2
WORKDIR /go-tls
COPY go.mod main.go ./
# TechEmpower builds its Go server with the same settings.
RUN GOAMD64=v3 go build -ldflags="-s -w" -o app .
