package main

import (
	"bufio"
	"bytes"
	"encoding/binary"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"log"
	"net"
	"net/http"
	"os"
	"runtime"
	"strconv"
	"strings"
	"syscall"
	"time"

	hdr "github.com/HdrHistogram/hdrhistogram-go"

	"hirsel-http-bench/payload"
)

const requestTimeout = 5 * time.Second

type target struct {
	address string
	// protocol is h1 over bare TCP, or h2 or h3 over TLS 1.3.
	protocol string
	path     string
	wire     string
	expect   expectation
	// raw is the reply body length of the raw TCP control route, zero for HTTP routes.
	raw int
}

// rawLimit is the largest raw control reply, netload's TCP body bound.
const rawLimit = 4 << 20

// rawRoute reads `raw/N`, the loopback TCP control for HTTP rows. It speaks netload's TCP
// framing: the request is [seq u64 LE][N u32 LE] and the reply is [seq u64 LE] then body(N),
// whose byte j is (j*7+3)%251. It carries the same arrival schedule over bare TCP.
func rawRoute(route string) (int, expectation, bool) {
	text, ok := strings.CutPrefix(route, "raw/")
	if !ok {
		return 0, expectation{}, false
	}
	n, err := strconv.Atoi(text)
	if err != nil || n < 1 || n > rawLimit {
		return 0, expectation{}, false
	}
	want := make([]byte, n)
	for j := range want {
		want[j] = byte((j*7 + 3) % 251)
	}
	return n, expectation{"raw", 8 + n, func(body []byte) bool { return bytes.Equal(body, want) }}, true
}

// verifyRaw checks one raw control reply: the echoed sequence number, then the body.
func (t target) verifyRaw(seq uint64, reply []byte) error {
	if got := binary.LittleEndian.Uint64(reply[:8]); got != seq {
		return fmt.Errorf("raw reply for sequence %d answered %d", seq, got)
	}
	if !t.expect.accept(reply[8:]) {
		return fmt.Errorf("raw reply body differs from body(%d)", t.raw)
	}
	return nil
}

func (t target) exchangeRaw(conn net.Conn, reader *bufio.Reader, buffer []byte, at time.Time) error {
	seq := uint64(at.UnixNano())
	var request [12]byte
	binary.LittleEndian.PutUint64(request[:8], seq)
	binary.LittleEndian.PutUint32(request[8:], uint32(t.raw))
	if _, err := conn.Write(request[:]); err != nil {
		return err
	}
	reply := buffer[:8+t.raw]
	if _, err := io.ReadFull(reader, reply); err != nil {
		return err
	}
	if err := t.verifyRaw(seq, reply); err != nil {
		return invalidReply{err}
	}
	return nil
}

type expectation struct {
	kind   string
	limit  int
	accept func([]byte) bool
}

var small = map[string]expectation{
	"plaintext": {"text/plain", 128, func(body []byte) bool { return string(body) == "Hello, world" }},
	"json": {"application/json", 128, func(body []byte) bool {
		return string(body) == `{"message":"Hello, world"}`
	}},
	"store/fsync-per-tx": {"text/plain", 128, func(body []byte) bool {
		value, err := strconv.ParseUint(string(body), 10, 64)
		return err == nil && value > 0
	}},
}

// expect builds the route's expectation. Only the opt-in bulk route, a
// precomputed reply larger than every server's writer buffer, builds its body.
func expect(route string) (expectation, bool) {
	if route == "bulk" {
		bulk := payload.Bytes()
		return expectation{"application/octet-stream", payload.Size,
			func(body []byte) bool { return bytes.Equal(body, bulk) }}, true
	}
	if route == "store/group-commit" {
		return small["store/fsync-per-tx"], true
	}
	e, known := small[route]
	return e, known
}

type sample struct {
	latency        time.Duration
	sentLate       time.Duration
	completed      bool
	afterStop      time.Duration
	warm           bool
	requestFailure string
	// invalid marks a failure where the server answered with the wrong reply.
	invalid bool
}

// invalidReply is a reply that arrived but differs from the route's expected response.
type invalidReply struct{ error }

func (t target) verify(response *http.Response, buffer []byte) error {
	defer response.Body.Close()
	if response.StatusCode != http.StatusOK || response.Close ||
		response.ContentLength < 1 || response.ContentLength > int64(t.expect.limit) {
		return fmt.Errorf("unexpected response status or framing: %s, length %d",
			response.Status, response.ContentLength)
	}
	body := buffer[:response.ContentLength]
	if _, err := io.ReadFull(response.Body, body); err != nil {
		return err
	}
	kind := response.Header.Get("Content-Type")
	if kind == t.expect.kind && t.expect.accept(body) {
		return nil
	}
	return fmt.Errorf("unexpected %s response: %q, %d bytes %.128q", t.path, kind, len(body), body)
}

func (t target) exchange(conn net.Conn, reader *bufio.Reader, buffer []byte, at, stop time.Time) (sample, error) {
	deadline := at.Add(requestTimeout)
	if err := conn.SetDeadline(deadline); err != nil {
		return sample{}, err
	}
	late := time.Since(at)
	if t.raw > 0 {
		if err := t.exchangeRaw(conn, reader, buffer, at); err != nil {
			return sample{}, err
		}
	} else {
		if _, err := io.WriteString(conn, t.wire); err != nil {
			return sample{}, err
		}
		response, err := http.ReadResponse(reader, nil)
		if err != nil {
			return sample{}, err
		}
		if err := t.verify(response, buffer); err != nil {
			return sample{}, invalidReply{err}
		}
	}
	now := time.Now()
	return sample{latency: now.Sub(at), sentLate: late, completed: true, afterStop: now.Sub(stop)}, nil
}

// server reads the Server header over a connection of its own, before the schedule starts.
func (t target) server() (string, error) {
	conn, err := net.DialTimeout("tcp4", t.address, requestTimeout)
	if err != nil {
		return "", err
	}
	defer conn.Close()
	if err := conn.SetDeadline(time.Now().Add(requestTimeout)); err != nil {
		return "", err
	}
	if _, err := io.WriteString(conn, t.wire); err != nil {
		return "", err
	}
	response, err := http.ReadResponse(bufio.NewReader(conn), nil)
	if err != nil {
		return "", err
	}
	return response.Header.Get("Server"), t.verify(response, make([]byte, t.expect.limit))
}

// worker marks every arrival scheduled before measured as warmup, which collect discards.
func worker(t target, initial net.Conn, jobs <-chan time.Time, out chan<- sample, measured, stop time.Time) {
	conn := initial
	reader := bufio.NewReader(conn)
	buffer := make([]byte, t.expect.limit)
	defer func() {
		if conn != nil {
			conn.Close()
		}
	}()
	for scheduled := range jobs {
		left := scheduled.Add(requestTimeout).Sub(time.Now())
		warm := scheduled.Before(measured)
		if left <= 0 {
			out <- sample{requestFailure: "arrival expired in client queue", warm: warm}
			continue
		}
		if conn == nil {
			var err error
			conn, err = net.DialTimeout("tcp4", t.address, left)
			if err != nil {
				out <- sample{requestFailure: err.Error(), warm: warm}
				continue
			}
			reader.Reset(conn)
		}
		observation, err := t.exchange(conn, reader, buffer, scheduled, stop)
		if err != nil {
			conn.Close()
			conn = nil
			observation.requestFailure = err.Error()
			observation.invalid = errors.As(err, new(invalidReply))
		}
		observation.warm = warm
		out <- observation
	}
	out <- sample{requestFailure: ""}
}

type result struct {
	Route    string
	Protocol string
	// Server is the reply's Server header, which names and versions a peer.
	Server string
	// TLS is the negotiated version, cipher suite, group and ALPN, empty over bare TCP.
	TLS string
	// Streams is the concurrency asked for per connection and InFlight the most any connection
	// carried, which is lower when an h2 server admits fewer.
	Streams     int
	InFlight    int
	Procs       int
	Rate        int
	Seconds     int
	Warmup      int
	Connections int
	Offered     int
	Completed   int
	OnTime      int
	Dropped     int
	Failed      int
	// Invalid counts failures where a reply arrived but was wrong; Failed includes them.
	Invalid int
	// Total counts every complete response, warmup included, for whole-process costs.
	Total        int
	FirstFailure string
	P50NS        int64
	P99NS        int64
	P999NS       int64
	MaxNS        int64
	SendP99NS    int64
	// Service includes the write, transport and validated response. Measure
	// each interval before taking quantiles, as send delay and latency can peak
	// on different requests. Drain excludes warmup and ends at the last reply.
	ServiceP50NS   int64
	ServiceP99NS   int64
	DrainNS        int64
	MeasuredFailed int
	// ClientCPU is the generator's user and system CPU time over the arrival window's wall time.
	ClientCPU float64
}

func collect(samples <-chan sample, workers int, done chan<- result) {
	histogram := hdr.New(1, int64(requestTimeout), 3)
	sendDelay := hdr.New(1, int64(requestTimeout), 3)
	service := hdr.New(1, int64(requestTimeout), 3)
	var r result
	for workers > 0 {
		s := <-samples
		switch {
		// Warmup completions carry no latency or count; a warmup failure still fails the run.
		case s.completed && s.warm:
			r.Total++
		case s.completed:
			r.Total++
			r.Completed++
			if s.afterStop < 0 {
				r.OnTime++
			} else {
				r.DrainNS = max(r.DrainNS, int64(s.afterStop))
			}
			r.MaxNS = max(r.MaxNS, int64(s.latency))
			if histogram.RecordValue(int64(s.latency)) != nil ||
				sendDelay.RecordValue(max(1, int64(s.sentLate))) != nil ||
				service.RecordValue(max(1, int64(s.latency-s.sentLate))) != nil {
				r.Failed++
				r.FirstFailure = "sample exceeded request timeout"
			}
		case s.requestFailure == "":
			workers--
		default:
			if !s.warm {
				r.MeasuredFailed++
			}
			r.Failed++
			if s.invalid {
				r.Invalid++
			}
			if r.FirstFailure == "" {
				r.FirstFailure = s.requestFailure
			}
		}
	}
	r.P50NS = histogram.ValueAtQuantile(50)
	r.P99NS = histogram.ValueAtQuantile(99)
	r.P999NS = histogram.ValueAtQuantile(99.9)
	r.SendP99NS = sendDelay.ValueAtQuantile(99)
	r.ServiceP50NS = service.ValueAtQuantile(50)
	r.ServiceP99NS = service.ValueAtQuantile(99)
	done <- r
}

func cpuTime() time.Duration {
	var usage syscall.Rusage
	if err := syscall.Getrusage(syscall.RUSAGE_SELF, &usage); err != nil {
		log.Fatal(err)
	}
	return time.Duration(usage.Utime.Nano() + usage.Stime.Nano())
}

func run(t target, rate, seconds, warmup, conns, streams int) (result, error) {
	var connections []net.Conn
	var sessions []*session
	r0 := result{Route: t.path, Protocol: t.protocol}
	if t.protocol == "h1" && t.raw == 0 {
		server, err := t.server()
		if err != nil {
			return r0, err
		}
		r0.Server = server
	}
	if t.protocol != "h1" {
		for range conns {
			s, err := dial(t)
			if err != nil {
				for _, previous := range sessions {
					previous.close()
				}
				return r0, err
			}
			sessions = append(sessions, s)
		}
		// One unscheduled request per connection finishes its settings exchange and names
		// the server before the schedule starts.
		for _, s := range sessions {
			server, err := s.probe(t)
			if err != nil {
				return r0, err
			}
			r0.Server = server
		}
		r0.TLS = sessions[0].tls
	}
	workers, inFlight := 0, 0
	carried := make([]int, len(sessions))
	for i, s := range sessions {
		n := s.workers(streams)
		if n < 1 {
			return r0, errors.New("the server admits no concurrent requests")
		}
		carried[i], workers, inFlight = n, workers+n, max(inFlight, n)
	}
	for range conns - len(sessions) {
		conn, err := net.DialTimeout("tcp4", t.address, requestTimeout)
		if err != nil {
			for _, previous := range connections {
				previous.Close()
			}
			return r0, err
		}
		connections = append(connections, conn)
		workers, inFlight = workers+1, 1
	}
	arrivals, err := newPacer()
	if err != nil {
		return r0, err
	}
	defer arrivals.close()
	jobs := make(chan time.Time, 4096)
	samples := make(chan sample, workers)
	done := make(chan result, 1)
	start := time.Now().Add(250 * time.Millisecond)
	// The first warmup seconds run at the same rate and are then discarded.
	measured := start.Add(time.Duration(warmup) * time.Second)
	stop := measured.Add(time.Duration(seconds) * time.Second)
	go collect(samples, workers, done)
	for _, conn := range connections {
		go worker(t, conn, jobs, samples, measured, stop)
	}
	for i, s := range sessions {
		for range carried[i] {
			go s.worker(t, jobs, samples, measured, stop)
		}
	}
	time.Sleep(time.Until(start))
	warm := rate * warmup
	offered := rate * seconds
	dropped := 0
	var cpu time.Duration
	for index := 0; index < warm+offered; index++ {
		scheduled := start.Add(time.Duration(int64(index) * int64(time.Second) / int64(rate)))
		if err := arrivals.until(scheduled); err != nil {
			return r0, err
		}
		// The CPU share covers only the measured arrival window.
		if index == warm {
			cpu = cpuTime()
		}
		select {
		case jobs <- scheduled:
		default:
			if index >= warm {
				dropped++
			}
		}
	}
	// Closing the queue wakes every idle worker to hang up, so it waits for the window's end
	// rather than delaying the last replies.
	if err := arrivals.until(stop); err != nil {
		return r0, err
	}
	close(jobs)
	r := <-done
	for _, s := range sessions {
		s.close()
	}
	r.Route, r.Protocol, r.Server, r.TLS = t.path, t.protocol, r0.Server, r0.TLS
	r.Streams, r.InFlight, r.Procs = streams, inFlight, runtime.GOMAXPROCS(0)
	r.Rate, r.Seconds, r.Warmup, r.Connections = rate, seconds, warmup, conns
	r.Offered, r.Dropped = offered, dropped
	r.ClientCPU = float64(cpuTime()-cpu) / float64(time.Since(measured))
	if r.Offered != r.Dropped+r.Completed+r.MeasuredFailed {
		return r, errors.New("scheduled requests do not reconcile")
	}
	if r.Completed == 0 {
		return r, errors.New("no complete responses")
	}
	return r, nil
}

func main() {
	address := flag.String("address", "", "loopback listener address")
	route := flag.String("route", "", "plaintext, json, store/fsync-per-tx, store/group-commit, bulk or raw/N")
	rate := flag.Int("rate", 0, "fixed arrivals per second")
	seconds := flag.Int("seconds", 0, "duration of the measured arrival schedule")
	warmup := flag.Int("warmup", 0, "seconds of arrivals before the measured schedule, discarded")
	workers := flag.Int("connections", 64, "number of persistent connections")
	protocol := flag.String("protocol", "h1", "h1 over bare TCP, or h2 or h3 over TLS 1.3")
	streams := flag.Int("streams", 1, "concurrent requests per h2 or h3 connection")
	procs := flag.Int("procs", 1, "processors the generator may use")
	flag.Parse()
	if *address == "" || *rate < 1 || *rate > 1_000_000 || *seconds < 1 ||
		*seconds > 7200 || *warmup < 0 || *warmup > 60 || *workers < 1 || *workers > 256 ||
		*procs < 1 || *procs > 16 || *streams < 1 || *streams**workers > 256 ||
		(*protocol != "h1" && *protocol != "h2" && *protocol != "h3") ||
		(*protocol == "h1" && *streams != 1) {
		log.Fatal("invalid load configuration")
	}
	runtime.GOMAXPROCS(*procs)
	path := "/" + *route
	t := target{address: *address, protocol: *protocol, path: path,
		wire: "GET " + path + " HTTP/1.1\r\nHost: localhost\r\nConnection: keep-alive\r\n\r\n"}
	if n, e, raw := rawRoute(*route); raw && *protocol == "h1" {
		t.raw, t.expect = n, e
	} else if e, known := expect(*route); known {
		t.expect = e
	} else {
		log.Fatal("unknown route")
	}
	if *protocol != "h1" {
		// TLS rows fetch the static file `plaintext`, which has no extension to type it.
		t.expect.kind = "application/octet-stream"
	}
	r, err := run(t, *rate, *seconds, *warmup, *workers, *streams)
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
	}
	if err := json.NewEncoder(os.Stdout).Encode(r); err != nil {
		log.Fatal(err)
	}
}
