package main

import (
	"context"
	"crypto/tls"
	"errors"
	"fmt"
	"net"
	"net/http"
	"time"

	"github.com/quic-go/quic-go"
	"github.com/quic-go/quic-go/http3"
	"golang.org/x/net/http2"
)

// session is one persistent h2 or h3 connection. It never reconnects: a lost connection fails
// every later arrival scheduled on it, so a handshake cannot enter a steady-state sample.
type session struct {
	send  func(*http.Request) (*http.Response, error)
	close func()
	tls   string
	// limit reports how many concurrent requests the server admits, once a reply has arrived.
	// It is nil for h3, where opening a stream past the limit waits without deadlocking.
	limit func() int
}

func describe(s tls.ConnectionState) string {
	return fmt.Sprintf("%s %s %s %s", tls.VersionName(s.Version),
		tls.CipherSuiteName(s.CipherSuite), s.CurveID, s.NegotiatedProtocol)
}

// dial pins TLS 1.3 and X25519 so every server under one row does the same key exchange. The
// loopback fixture certificates are self-signed.
func dial(t target) (*session, error) {
	config := &tls.Config{ServerName: "localhost", InsecureSkipVerify: true, NextProtos: []string{t.protocol},
		MinVersion: tls.VersionTLS13, CurvePreferences: []tls.CurveID{tls.X25519}}
	ctx, cancel := context.WithTimeout(context.Background(), requestTimeout)
	defer cancel()
	if t.protocol == "h3" {
		conn, err := quic.DialAddr(ctx, t.address, config, &quic.Config{KeepAlivePeriod: 5 * time.Second})
		if err != nil {
			return nil, err
		}
		client := (&http3.Transport{DisableCompression: true}).NewClientConn(conn)
		return &session{client.RoundTrip, func() { conn.CloseWithError(0x100, "") },
			describe(conn.ConnectionState().TLS), nil}, nil
	}
	conn, err := (&tls.Dialer{NetDialer: &net.Dialer{}, Config: config}).DialContext(ctx, "tcp4", t.address)
	if err != nil {
		return nil, err
	}
	state := conn.(*tls.Conn).ConnectionState()
	if state.NegotiatedProtocol != "h2" {
		conn.Close()
		return nil, errors.New("the server did not negotiate h2")
	}
	client, err := (&http2.Transport{DisableCompression: true}).NewClientConn(conn)
	if err != nil {
		conn.Close()
		return nil, err
	}
	return &session{client.RoundTrip, func() { client.Close() }, describe(state),
		func() int { return int(client.State().MaxConcurrentStreams) }}, nil
}

// workers is how many of the wanted concurrent requests the connection may carry. Go's client
// deadlocks when more wait on one h2 connection than the server admits: each waiting request
// holds a slot, so the first in line never gets one.
func (s *session) workers(streams int) int {
	if s.limit == nil {
		return streams
	}
	return min(streams, s.limit())
}

func (s *session) request(t target, deadline time.Time, buffer []byte) (string, error) {
	ctx, cancel := context.WithDeadline(context.Background(), deadline)
	defer cancel()
	request, err := http.NewRequestWithContext(ctx, http.MethodGet, "https://localhost"+t.path, nil)
	if err != nil {
		return "", err
	}
	response, err := s.send(request)
	if err != nil {
		return "", err
	}
	if err := t.verify(response, buffer); err != nil {
		if ctx.Err() != nil {
			return "", err
		}
		return "", invalidReply{err}
	}
	return response.Header.Get("Server"), nil
}

func (s *session) probe(t target) (string, error) {
	return s.request(t, time.Now().Add(requestTimeout), make([]byte, t.expect.limit))
}

func (s *session) worker(t target, jobs <-chan time.Time, out chan<- sample, measured, stop time.Time) {
	buffer := make([]byte, t.expect.limit)
	for scheduled := range jobs {
		observation := sample{warm: scheduled.Before(measured)}
		late := time.Since(scheduled)
		if late >= requestTimeout {
			observation.requestFailure = "arrival expired in client queue"
		} else if _, err := s.request(t, scheduled.Add(requestTimeout), buffer); err != nil {
			observation.requestFailure = err.Error()
			observation.invalid = errors.As(err, new(invalidReply))
		} else {
			now := time.Now()
			observation.latency, observation.sentLate = now.Sub(scheduled), late
			observation.completed, observation.afterStop = true, now.Sub(stop)
		}
		out <- observation
	}
	out <- sample{requestFailure: ""}
}
