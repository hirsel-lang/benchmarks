package main

import (
	"bufio"
	"bytes"
	"encoding/binary"
	"errors"
	"fmt"
	"net"
	"net/http"
	"net/http/httptest"
	"sync/atomic"
	"testing"
	"time"

	"hirsel-http-bench/payload"
)

// check parses one wire reply and validates it as the route's response.
func check(route string, length int, kind string, body []byte) error {
	var wire bytes.Buffer
	fmt.Fprintf(&wire, "HTTP/1.1 200 OK\r\nContent-Type: %s\r\nContent-Length: %d\r\n\r\n", kind, length)
	wire.Write(body)
	response, err := http.ReadResponse(bufio.NewReader(&wire), nil)
	if err != nil {
		return err
	}
	e, _ := expect(route)
	t := target{path: "/" + route, expect: e}
	return t.verify(response, make([]byte, t.expect.limit))
}

func TestBulkValidation(t *testing.T) {
	const kind = "application/octet-stream"
	// The oracle is the formula itself, independent of payload.Bytes and its copy in the loader.
	exact := make([]byte, payload.Size)
	for i := range exact {
		exact[i] = byte(33 + uint64(i)*2654435761/65536%94)
	}
	if err := check("bulk", payload.Size, kind, exact); err != nil {
		t.Fatalf("exact reply rejected: %v", err)
	}
	corrupt := bytes.Clone(exact)
	corrupt[payload.Size-1] ^= 1
	short := exact[:payload.Size-1]
	long := append(bytes.Clone(exact), '!')
	for name, c := range map[string]struct {
		length int
		kind   string
		body   []byte
	}{
		"final byte corrupted":     {payload.Size, kind, corrupt},
		"truncated before the end": {payload.Size, kind, short},
		"shorter Content-Length":   {payload.Size - 1, kind, short},
		"longer Content-Length":    {payload.Size + 1, kind, long},
		"wrong content type":       {payload.Size, "text/plain", exact},
	} {
		if check("bulk", c.length, c.kind, c.body) == nil {
			t.Errorf("%s: reply accepted", name)
		}
	}
}

func TestSmallRoutesKeepTheirLimit(t *testing.T) {
	if err := check("plaintext", 12, "text/plain", []byte("Hello, world")); err != nil {
		t.Fatalf("plaintext reply rejected: %v", err)
	}
	padded := append([]byte("Hello, world"), bytes.Repeat([]byte(" "), 117)...)
	if check("plaintext", len(padded), "text/plain", padded) == nil {
		t.Fatal("129-byte plaintext reply accepted")
	}
}

func TestStoreRequiresExplicitDurability(t *testing.T) {
	if _, ok := expect("store"); ok {
		t.Fatal("unqualified store accepted")
	}
	for _, route := range []string{"store/fsync-per-tx", "store/group-commit"} {
		if err := check(route, 2, "text/plain", []byte("42")); err != nil {
			t.Fatalf("%s: %v", route, err)
		}
		if err := check(route, 1, "text/plain", []byte("0")); err == nil {
			t.Fatal("accepted zero counter")
		}
	}
}

func TestRawControlChecksSequenceAndEveryBodyByte(t *testing.T) {
	n, e, ok := rawRoute("raw/1024")
	if !ok || n != 1024 {
		t.Fatal("raw/1024 not recognised")
	}
	c := target{expect: e, raw: n}
	// Hand-derived from netload's body(n): byte j is (j*7+3)%251.
	reply := make([]byte, 8+n)
	binary.LittleEndian.PutUint64(reply, 77)
	for j := 0; j < n; j++ {
		reply[8+j] = byte((j*7 + 3) % 251)
	}
	if reply[8+36] != 4 || reply[8+1023] != byte((1023*7+3)%251) {
		t.Fatal("hand-derived body is wrong")
	}
	if err := c.verifyRaw(77, reply); err != nil {
		t.Fatalf("exact reply rejected: %v", err)
	}
	if c.verifyRaw(78, reply) == nil {
		t.Error("reply to another sequence accepted")
	}
	reply[8+n-1] ^= 1
	if c.verifyRaw(77, reply) == nil {
		t.Error("corrupted final byte accepted")
	}
	for _, bad := range []string{"raw/0", "raw/x", "raw/4194305", "raw"} {
		if _, _, ok := rawRoute(bad); ok {
			t.Errorf("%s accepted", bad)
		}
	}
}

// A wrong reply is an invalid reply; a connection that closes before replying is not, so
// overload never reads as a server answering wrongly.
func TestOnlyAWrongReplyCountsAsInvalid(t *testing.T) {
	n, e, _ := rawRoute("raw/16")
	c := target{expect: e, raw: n}
	for name, c2 := range map[string]struct {
		answer  func(net.Conn)
		invalid bool
	}{
		"wrong body": {func(server net.Conn) {
			var request [12]byte
			server.Read(request[:])
			reply := make([]byte, 8+n)
			copy(reply, request[:8])
			server.Write(reply)
		}, true},
		"closed before reply": {func(server net.Conn) {
			var request [12]byte
			server.Read(request[:])
			server.Close()
		}, false},
	} {
		client, server := net.Pipe()
		go c2.answer(server)
		_, err := c.exchange(client, bufio.NewReader(client), make([]byte, c.expect.limit),
			time.Now(), time.Now().Add(time.Second))
		client.Close()
		if err == nil {
			t.Fatalf("%s: exchange succeeded", name)
		}
		if got := errors.As(err, new(invalidReply)); got != c2.invalid {
			t.Errorf("%s: invalid = %v, want %v (%v)", name, got, c2.invalid, err)
		}
	}
}

func TestScheduledIntervals(t *testing.T) {
	samples := make(chan sample, 6)
	samples <- sample{warm: true, completed: true, latency: time.Second, afterStop: time.Second}
	samples <- sample{warm: true, requestFailure: "warmup"}
	samples <- sample{completed: true, latency: 950, sentLate: 900, afterStop: -1}
	samples <- sample{completed: true, latency: 700, sentLate: 100, afterStop: 31}
	samples <- sample{requestFailure: "measured"}
	samples <- sample{}
	done := make(chan result, 1)
	collect(samples, 1, done)
	r := <-done
	if r.Completed != 2 || r.OnTime != 1 || r.Total != 3 || r.MeasuredFailed != 1 || r.Failed != 2 {
		t.Fatalf("incorrect outcome counts %+v", r)
	}
	if r.P99NS != 950 || r.SendP99NS != 900 || r.ServiceP99NS != 600 || r.DrainNS != 31 {
		t.Fatalf("incorrect interval split %+v", r)
	}
}

// Go's client deadlocks once more requests wait on an h2 connection than the server admits, so a
// saturated run asking for more than that must still answer everything it sent.
func TestH2StaysWithinTheServersStreamLimit(t *testing.T) {
	const limit = 26
	var live, most atomic.Int64
	server := httptest.NewUnstartedServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		now := live.Add(1)
		defer live.Add(-1)
		for seen := most.Load(); now > seen && !most.CompareAndSwap(seen, now); seen = most.Load() {
		}
		time.Sleep(2 * time.Millisecond)
		w.Header().Set("Content-Type", "application/octet-stream")
		fmt.Fprint(w, "Hello, world")
	}))
	server.EnableHTTP2 = true
	server.Config.HTTP2 = &http.HTTP2Config{MaxConcurrentStreams: limit}
	server.StartTLS()
	defer server.Close()
	e, _ := expect("plaintext")
	e.kind = "application/octet-stream"
	c := target{address: server.Listener.Addr().String(), protocol: "h2", path: "/plaintext", expect: e}
	r, err := run(c, 20000, 1, 0, 2, 64)
	if err != nil || r.Failed != 0 {
		t.Fatalf("%d requests failed, first %q: %v", r.Failed, r.FirstFailure, err)
	}
	if r.Streams != 64 || r.InFlight != limit || most.Load() != 2*limit {
		t.Fatalf("asked %d, carried %d per connection, server saw %d on two", r.Streams, r.InFlight, most.Load())
	}
}
