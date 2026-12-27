package main

import (
	"bufio"
	"encoding/binary"
	"errors"
	"fmt"
	"io"
	"net"
	"os"
	"sort"
	"strconv"
	"syscall"
	"time"
)

func number(s string) uint64 {
	n, err := strconv.ParseUint(s, 10, 64)
	if err != nil {
		panic(err)
	}
	return n
}

func transform(value, grain uint64, mixed bool) uint64 {
	if mixed && value%4 != 0 {
		return value
	}
	return kernel(value, grain)
}

func serve(rounds uint64, args []string, mixed bool) {
	grain, clients := number(args[0]), number(args[2])
	listener, err := net.Listen("tcp4", "127.0.0.1:"+args[1])
	if err != nil {
		panic(err)
	}
	defer listener.Close()
	fmt.Fprintf(os.Stderr, "listening=%d\n", listener.Addr().(*net.TCPAddr).Port)
	jobs := make([]chan uint64, 0, clients)
	for uint64(len(jobs)) < clients {
		c, err := listener.Accept()
		if err != nil {
			panic(err)
		}
		if !c.RemoteAddr().(*net.TCPAddr).IP.Equal(net.IPv4(127, 0, 0, 2)) {
			c.Close()
			continue
		}
		jobs = append(jobs, grainJob(func() uint64 {
			defer c.Close()
			var sum uint64
			var b [8]byte
			for range rounds {
				if _, err := io.ReadFull(c, b[:]); err != nil {
					panic(err)
				}
				value := transform(binary.LittleEndian.Uint64(b[:]), grain, mixed)
				binary.LittleEndian.PutUint64(b[:], value)
				if _, err := c.Write(b[:]); err != nil {
					panic(err)
				}
				sum += value
			}
			return sum
		}))
	}
	var sum uint64
	for _, job := range jobs {
		sum += <-job
	}
	fmt.Println(rounds*clients, sum)
}

type arrival struct {
	sent, received   time.Time
	sendErr, recvErr error
	value            uint64
}

type change struct {
	at    time.Time
	delta int
}

func report(events []arrival, at func(int) time.Time, deadline time.Duration, grain uint64, mixed bool, clients int, outcomes io.Writer) bool {
	var receipt *bufio.Writer
	if outcomes != nil {
		receipt = bufio.NewWriter(outcomes)
		fmt.Fprintf(receipt, "deadline-ns %d\n", deadline.Nanoseconds())
		for lane := range clients {
			fmt.Fprintf(receipt, "sender %d %d\n", lane+1, len(events)/clients)
		}
	}
	var ontime, late, refused, failures, timeouts, misses, lateEffects int
	var last time.Time
	var sum uint64
	var latency []time.Duration
	var changes []change
	for i, r := range events {
		due := at(i)
		good := r.sendErr == nil && r.recvErr == nil && r.value == transform(uint64(i+1), grain, mixed)
		if r.sendErr == nil {
			changes = append(changes, change{r.sent, 1})
			if r.recvErr == nil {
				changes = append(changes, change{r.received, -1})
			}
		}
		if r.received.After(last) {
			last = r.received
		}
		elapsed := r.received.Sub(due)
		var outcome string
		switch {
		case r.sent.IsZero() || r.sent.Sub(due) > deadline:
			outcome = "generator_miss"
			misses++
			if good {
				lateEffects++
			}
		case r.sendErr != nil || r.recvErr != nil:
			err := r.sendErr
			if err == nil {
				err = r.recvErr
			}
			if errors.Is(err, syscall.ECONNREFUSED) {
				outcome = "refusal"
				refused++
			} else if e, ok := err.(net.Error); ok && e.Timeout() {
				outcome = "timeout"
				timeouts++
			} else {
				outcome = "failure"
				failures++
			}
		case !good || elapsed < 0:
			outcome = "failure"
			failures++
		case elapsed > deadline:
			outcome = "late"
			late++
		default:
			outcome = "on_time"
			ontime++
		}
		success := outcome == "on_time" || outcome == "late"
		if success {
			sum += r.value
			latency = append(latency, elapsed)
		}
		if receipt != nil {
			ns := "-"
			if success {
				ns = strconv.FormatInt(elapsed.Nanoseconds(), 10)
			}
			fmt.Fprintf(receipt, "%d %d %s %s\n", i+1, i%clients+1, outcome, ns)
		}
	}
	if receipt != nil {
		if err := receipt.Flush(); err != nil {
			panic(err)
		}
	}
	if ontime+late+refused+failures+timeouts+misses != len(events) {
		panic("accounting")
	}
	sort.SliceStable(changes, func(i, j int) bool { return changes[i].at.Before(changes[j].at) })
	pending, peak := 0, 0
	for _, e := range changes {
		pending += e.delta
		peak = max(peak, pending)
	}
	sort.Slice(latency, func(i, j int) bool { return latency[i] < latency[j] })
	fmt.Fprintf(os.Stderr, "offered=%d ontime=%d late=%d refused=%d failure=%d timeout=%d missed=%d late-effects=%d peak=%d pending=%d drain-ns=%d samples=%d", len(events), ontime, late, refused, failures, timeouts, misses, lateEffects, peak, pending, max(0, last.Sub(at(len(events)-1))), len(latency))
	if len(latency) > 0 {
		for _, p := range []int{50, 95, 99, 100} {
			fmt.Fprintf(os.Stderr, " p%d-ns=%d", p, latency[(len(latency)*p+99)/100-1])
		}
	}
	fmt.Fprintln(os.Stderr)
	fmt.Println(len(latency), sum)
	return refused == 0 && misses == 0 && failures == 0 && timeouts == 0 && pending == 0 && len(latency) == len(events)
}

// One writer and one reader per connection. Writers do not wait for replies.
func load(rounds uint64, args []string, mixed bool) {
	if len(args) != 6 && (len(args) != 8 || args[6] != "--outcomes" || args[7] == "") {
		panic("expected GRAIN PORT CLIENTS RATE DEADLINE_MS SLOW_MS [--outcomes PATH]")
	}
	grain, clients, rate := number(args[0]), number(args[2]), number(args[3])
	deadline := time.Duration(number(args[4])) * time.Millisecond
	slow := time.Duration(number(args[5])) * time.Millisecond
	if clients == 0 || rounds == 0 || rate == 0 || deadline <= 0 {
		panic("empty schedule")
	}
	d := net.Dialer{LocalAddr: &net.TCPAddr{IP: net.IPv4(127, 0, 0, 2)}, Timeout: 5 * time.Second}
	sockets := make([]net.Conn, clients)
	for i := range sockets {
		c, err := d.Dial("tcp4", "127.0.0.1:"+args[1])
		if err != nil {
			panic(err)
		}
		defer c.Close()
		sockets[i] = c
	}
	events := make([]arrival, clients*rounds)
	start := time.Now().Add(100 * time.Millisecond)
	at := func(i int) time.Time { return start.Add(time.Duration(uint64(i) * 1e9 / rate)) }
	done := make(chan struct{}, 2*clients)
	for lane, c := range sockets {
		if err := c.SetDeadline(at(len(events)).Add(10 * time.Second)); err != nil {
			panic(err)
		}
		go func() {
			var buf [8]byte
			for i := lane; i < len(events); i += len(sockets) {
				time.Sleep(time.Until(at(i)))
				binary.LittleEndian.PutUint64(buf[:], uint64(i+1))
				events[i].sent = time.Now()
				_, events[i].sendErr = c.Write(buf[:])
			}
			done <- struct{}{}
		}()
		go func() {
			if lane == 0 {
				time.Sleep(time.Until(start.Add(slow)))
			}
			var buf [8]byte
			for i := lane; i < len(events); i += len(sockets) {
				_, events[i].recvErr = io.ReadFull(c, buf[:])
				events[i].received = time.Now()
				events[i].value = binary.LittleEndian.Uint64(buf[:])
			}
			done <- struct{}{}
		}()
	}
	for range 2 * clients {
		<-done
	}
	var outcomes io.WriteCloser
	if len(args) == 8 {
		f, err := os.OpenFile(args[7], os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0600)
		if err != nil {
			panic(err)
		}
		outcomes = f
	}
	ok := report(events, at, deadline, grain, mixed, len(sockets), outcomes)
	if outcomes != nil {
		if err := outcomes.Close(); err != nil {
			panic(err)
		}
	}
	if !ok {
		os.Exit(1)
	}
}
