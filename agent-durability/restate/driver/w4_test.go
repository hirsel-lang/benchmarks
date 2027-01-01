package main

import (
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"
)

func binary(t *testing.T, name string) string {
	t.Helper()
	bin := os.Getenv(name)
	if bin == "" {
		t.Fatalf("set %s to the built executable", name)
	}
	bin, err := filepath.Abs(bin)
	if err != nil {
		t.Fatal(err)
	}
	return bin
}

func expect(t *testing.T, w *worker, request, expected string) {
	t.Helper()
	got, err := w.exchange(request)
	if err != nil || got != expected {
		t.Fatalf("%s: got %q with %v, want %q", request, got, err, expected)
	}
}

func TestResume(t *testing.T) {
	path := binary(t, "W4_PARENT")
	cfg := settings{Parent: path, Child: path, Parents: 1, Branches: width}
	state := t.TempDir()
	const id = "crash-after-commit"
	open := func() *fleet {
		f, err := newFleet(cfg, state, os.Stderr)
		if err != nil {
			t.Fatal(err)
		}
		return f
	}
	f := open()
	expect(t, f.parents[0], "A "+id, "DISPATCH")
	start := shard(id, width)
	for i := range width {
		w := f.children[(start+i)%width]
		for range i % (depth + 1) {
			expect(t, w, fmt.Sprintf("S %s %d", id, i), "OK 1 "+expected(i))
		}
	}
	for _, w := range f.all() {
		proc := w.cmd.Process
		comm, err := exec.Command("ps", "-o", "comm=", "-p", fmt.Sprint(proc.Pid)).Output()
		if err != nil || strings.TrimSpace(string(comm)) != filepath.Base(path) || filepath.Base(path) != "worker" {
			_ = f.close()
			t.Fatal("failed to identify isolated test worker")
		}
		if err = proc.Kill(); err != nil {
			t.Fatal(err)
		}
		if err = w.close(); err == nil {
			t.Fatal("test worker exited normally")
		}
	}
	f = open()
	defer f.close()
	got, err := f.process(id)
	if err != nil || len(got) != width {
		t.Fatal(got, err)
	}
	for i := range width {
		if got[i] != expected(i) {
			t.Fatal(i, got[i])
		}
		ran := f.children[(start+i)%width].steps.Load()
		if int(ran) != depth-i%(depth+1) {
			t.Fatalf("child %d repeated work or missed steps: %d", i, ran)
		}
	}
	if err = f.verify(1); err != nil {
		t.Fatal(err)
	}
}

func TestReplay(t *testing.T) {
	cfg := settings{Parent: binary(t, "W4_PARENT"), Child: binary(t, "W4_CHILD"), Parents: 2, Branches: width}
	state := t.TempDir()
	for epoch := range 2 {
		f, err := newFleet(cfg, state, os.Stderr)
		if err != nil {
			t.Fatal(err)
		}
		var wg sync.WaitGroup
		for i := range 48 {
			wg.Add(1)
			go func() {
				defer wg.Done()
				values, err := f.process(fmt.Sprintf("test-%d", i%4))
				if err != nil || len(values) != width {
					t.Errorf("%v %v", values, err)
					return
				}
				for j, value := range values {
					if value != fmt.Sprintf("step-%d:%s", j, strings.Repeat("x", 121)) {
						t.Errorf("branch %d returned %q", j, value)
					}
				}
			}()
		}
		wg.Wait()
		if err = f.verify(4); err != nil {
			t.Error(err)
		}
		n, counts := f.counters()
		if n != int64((1-epoch)*4) {
			t.Errorf("extra joins: %d", n)
		}
		for i, c := range counts {
			if c != int64((1-epoch)*12) {
				t.Errorf("branch %d, %d executions", i, c)
			}
		}
		if err = f.close(); err != nil {
			t.Fatal(err)
		}
	}
}
func TestScoring(t *testing.T) {
	p := phase{Scheduled: 100, OK: 100, Latency: metrics{Count: 100, P99: 20}, Instance: map[string]float64{"a": 1, "b": 2, "c": 1000}, Source: "exact"}
	if !classify(p, 1000).Pass {
		t.Fatal("boundary rejected")
	}
	p.Instance["c"] = 1000.001
	if classify(p, 1000).Pass {
		t.Fatal("worst instance hidden in merged result")
	}
	p.Instance["c"] = 1
	for name, change := range map[string]func(*phase){
		"missing": func(p *phase) { p.OK-- }, "failed": func(p *phase) { p.Failed++ },
		"dropped": func(p *phase) { p.Dropped++ }, "approximate": func(p *phase) { p.Source = "hlog-approximate" },
		"truncated": func(p *phase) { p.Latency.Count-- },
	} {
		c := p
		change(&c)
		if classify(c, 1000).Pass {
			t.Error(name)
		}
	}
	for peak, want := range map[int]int{2775: 1943, 234: 164, 90: 63, 48: 34} {
		if percent(peak, 70) != want {
			t.Error(peak)
		}
	}
}

func TestClientLag(t *testing.T) {
	base := time.Unix(1000, 0)
	p := phase{Rate: 100, Start: base, End: base.Add(120 * time.Second), Lag: metrics{P99: 155}}
	for _, lag := range []int{20, 22, 46} {
		file, err := os.CreateTemp(t.TempDir(), "series")
		if err != nil {
			t.Fatal(err)
		}
		_, _ = io.WriteString(file, "unix_s,ok,send_lag_max_ms\n")
		for i := range 120 {
			count, delay := 100, 0
			if i >= 22 {
				count = 79
			}
			if i >= lag {
				delay = 105
			}
			fmt.Fprintf(file, "%d,%d,%d\n", 1000+i, count, delay)
		}
		if err = file.Close(); err != nil {
			t.Fatal(err)
		}
		g, err := reviewClient(report{Phases: []phase{p}}, nil, file.Name())
		if err != nil || g.BehindUnix != 1022 || g.LagOnsetUnix != int64(1000+lag) || g.Saturated != (lag <= 22) || !g.SaturatedAnytime {
			t.Fatal(g, err)
		}
	}
}
