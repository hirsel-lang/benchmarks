package main

import (
	"bytes"
	"os"
	"syscall"
	"testing"
	"time"
)

func TestWave(t *testing.T) {
	for rounds, want := range map[uint64]uint64{
		0: 136, 64: 775165198865712977, 640: 5530957477212872070, 6400: 8544098401616310247, 64000: 7717620291084393135,
	} {
		rows := grainIndependent(16, 1, rounds)
		if got, ok := validate("independent16", rows, 16, rounds); !ok || got != want {
			t.Fatalf("rounds %d: %d", rounds, got)
		}
	}
}

func TestEqualAggregates(t *testing.T) {
	rows := []answer{leaf(2, 0), leaf(2, 0), leaf(3, 0), leaf(3, 0)}
	if _, ok := validate("independent16", rows, 4, 0); ok {
		t.Fatal("duplicate completion accepted")
	}
	rows = []answer{{1, 2, 1}, {2, 1, 1}}
	if _, ok := validate("independent16", rows, 2, 0); ok {
		t.Fatal("swapped values accepted")
	}
	if _, ok := validate("pipeline", []answer{{1, 1, 7}}, 1, 0); ok {
		t.Fatal("missing stage accepted")
	}
	if matrix(1, true) != 65536 {
		t.Fatal("incomplete matrix")
	}
}

func TestBoundedQueues(t *testing.T) {
	for _, name := range []string{"single_pair", "pairs", "fanin", "fanout", "channel_hub", "pipeline", "spawn_tree"} {
		n := uint64(queue + 1)
		if name == "spawn_tree" {
			n = 1
		}
		count, rows := runGrain(name, n, 64)
		if _, ok := validate(name, rows, count, 64); !ok {
			t.Fatalf("invalid %s", name)
		}
	}
}

func TestArrivalAccounting(t *testing.T) {
	epoch := time.Now()
	at := func(i int) time.Time { return epoch.Add(time.Duration(i) * time.Millisecond) }
	entries := []arrival{{sent: epoch, received: at(2), value: 1}, {sent: at(1), received: at(30), value: 2}}
	if !report(entries, at, 10*time.Millisecond, 0, false, 2, nil) {
		t.Fatal("late but completed request lost")
	}
	entries[1].sent = at(21)
	if report(entries, at, 10*time.Millisecond, 0, false, 2, nil) {
		t.Fatal("generator miss scored")
	}
	entries[1].sent = at(1)
	entries[1].value = 1
	if report(entries, at, 10*time.Millisecond, 0, false, 2, nil) {
		t.Fatal("wrong response scored")
	}
}

func TestOutcomes(t *testing.T) {
	at := func(i int) time.Time { return time.Unix(1, int64(1000*i)) }
	events := make([]arrival, 6)
	for i := range events {
		events[i] = arrival{sent: at(i).Add(40), received: at(i).Add(100), value: uint64(i + 1)}
	}
	events[1].received = at(1).Add(101)
	events[2].sendErr = syscall.ECONNREFUSED
	events[3].value = 3
	events[4].recvErr = os.ErrDeadlineExceeded
	events[5].sent = at(5).Add(101)
	events[5].received = at(5).Add(111)
	var buf bytes.Buffer
	if report(events, at, 100*time.Nanosecond, 0, false, 2, &buf) {
		t.Fatal("invalid point accepted")
	}
	const want = `deadline-ns 100
sender 1 3
sender 2 3
1 1 on_time 100
2 2 late 101
3 1 refusal -
4 2 failure -
5 1 timeout -
6 2 generator_miss -
`
	if buf.String() != want {
		t.Fatalf("unexpected receipt %q", buf.String())
	}
}
