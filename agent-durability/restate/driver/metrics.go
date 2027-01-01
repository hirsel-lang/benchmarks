package main

import (
	"encoding/csv"
	"encoding/json"
	"fmt"
	"io"
	"io/fs"
	"math"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"slices"
	"strconv"
	"strings"
	"syscall"
	"time"
)

type sample struct {
	At                                         time.Time
	ServerCores                                float64
	RSSBytes, WriteBytes, DiskBytes, FreeBytes int64
	GeneratorCores                             [clients]float64
	Joins, Steps                               int64 `json:",omitempty"`
}
type counters struct {
	cpu, rss, writes int64
}

// The generator can be exiting at the last tick. Its CPU counters remain
// readable in stat after the kernel has withdrawn access to io.
func processStat(pid int) (counters, error) {
	data, err := os.ReadFile(fmt.Sprintf("/proc/%d/stat", pid))
	if err != nil {
		return counters{}, err
	}
	text := string(data)
	fields := strings.Fields(text[strings.LastIndex(text, ") ")+2:])
	if len(fields) < 22 {
		return counters{}, fmt.Errorf("short stat for %d", pid)
	}
	ut, err := strconv.ParseInt(fields[11], 10, 64)
	if err != nil {
		return counters{}, err
	}
	st, err := strconv.ParseInt(fields[12], 10, 64)
	if err != nil {
		return counters{}, err
	}
	rss, err := strconv.ParseInt(fields[21], 10, 64)
	if err != nil {
		return counters{}, err
	}
	return counters{cpu: ut + st, rss: rss * int64(os.Getpagesize())}, nil
}

func proc(pid int) (counters, error) {
	snapshot, err := processStat(pid)
	if err != nil {
		return counters{}, err
	}
	ioData, err := os.ReadFile(fmt.Sprintf("/proc/%d/io", pid))
	if err != nil {
		return counters{}, err
	}
	for _, line := range strings.Split(string(ioData), "\n") {
		if n, ok := strings.CutPrefix(line, "write_bytes: "); ok {
			snapshot.writes, err = strconv.ParseInt(n, 10, 64)
			return snapshot, err
		}
	}
	return counters{}, fmt.Errorf("missing write_bytes for %d", pid)
}
func (t *testbed) resource() (counters, error) {
	sum, err := proc(os.Getpid())
	if err != nil {
		return sum, err
	}
	for _, pid := range t.pids {
		c, err := proc(pid)
		if err != nil {
			return sum, fmt.Errorf("sampling worker %d: %w", pid, err)
		}
		sum.cpu += c.cpu
		sum.rss += c.rss
		sum.writes += c.writes
	}
	return sum, nil
}
func space(dir string) (int64, int64, error) {
	var s syscall.Statfs_t
	if err := syscall.Statfs(dir, &s); err != nil {
		return 0, 0, err
	}
	var bytes int64
	err := filepath.WalkDir(dir, func(path string, d fs.DirEntry, err error) error {
		if err != nil && os.IsNotExist(err) {
			return nil
		}
		if err != nil || d.IsDir() {
			return err
		}
		info, err := d.Info()
		if os.IsNotExist(err) {
			return nil
		}
		if err != nil {
			return err
		}
		bytes += info.Size()
		return nil
	})
	return bytes, int64(s.Bavail) * s.Bsize, err
}

func (t *testbed) monitor(dir string, jobs [clients]*exec.Cmd, done <-chan struct{}) ([]sample, error) {
	file, err := os.Create(filepath.Join(dir, "metrics.jsonl"))
	if err != nil {
		return nil, err
	}
	defer file.Close()
	out := json.NewEncoder(file)
	var rows []sample
	var previous [clients + 1]int64
	var disk, free int64
	tick := time.NewTicker(time.Second)
	defer tick.Stop()
	var last time.Time
	for {
		now := time.Now()
		c, err := t.resource()
		if err != nil {
			return rows, err
		}
		if len(rows)%15 == 0 {
			disk, free, err = space(t.state)
			if err != nil {
				return rows, err
			}
		}
		row := sample{At: now.UTC(), RSSBytes: c.rss, DiskBytes: disk, FreeBytes: free, WriteBytes: c.writes}
		if t.fleet != nil {
			joined, steps := t.fleet.counters()
			row.Joins = joined
			for _, v := range steps {
				row.Steps += v
			}
		}
		var cur [clients + 1]int64
		cur[clients] = c.cpu
		for i, job := range jobs {
			if job.Process == nil {
				return rows, fmt.Errorf("generator %d did not start", i)
			}
			snapshot, err := processStat(job.Process.Pid)
			if err != nil {
				if os.IsNotExist(err) {
					cur[i] = previous[i]
					continue
				}
				return rows, err
			}
			cur[i] = snapshot.cpu
		}
		if len(rows) > 0 {
			units := 100 * now.Sub(last).Seconds()
			row.ServerCores = float64(cur[clients]-previous[clients]) / units
			for i := range clients {
				row.GeneratorCores[i] = float64(cur[i]-previous[i]) / units
			}
		}
		rows = append(rows, row)
		last = now
		previous = cur
		if err = out.Encode(row); err != nil {
			return rows, err
		}
		select {
		case <-done:
			return rows, nil
		case <-tick.C:
		}
	}
}

type generator struct {
	BehindUnix, LagOnsetUnix                    int64
	MaxCores, MaxBeforeCores, MaxLagP99MS       float64
	MeasuredBefore, Saturated, SaturatedAnytime bool
}

func onset(phases []phase, path string) (int64, int64, error) {
	f, err := os.Open(path)
	if err != nil {
		return 0, 0, err
	}
	defer f.Close()
	r := csv.NewReader(f)
	header, err := r.Read()
	if err != nil {
		return 0, 0, err
	}
	ts, ok, lag := slices.Index(header, "unix_s"), slices.Index(header, "ok"), slices.Index(header, "send_lag_max_ms")
	if min(ts, ok, lag) < 0 {
		return 0, 0, fmt.Errorf("bad interval fields %v", header)
	}
	type second struct{ ok, lag float64 }
	series := map[int64]second{}
	for {
		line, err := r.Read()
		if err == io.EOF {
			break
		}
		if err != nil {
			return 0, 0, err
		}
		when, err := strconv.ParseInt(line[ts], 10, 64)
		if err != nil {
			return 0, 0, err
		}
		n, err := strconv.ParseFloat(line[ok], 64)
		if err != nil {
			return 0, 0, err
		}
		late := 0.0
		if line[lag] != "" {
			late, err = strconv.ParseFloat(line[lag], 64)
			if err != nil {
				return 0, 0, err
			}
		}
		series[when] = second{n, late}
	}
	var behind, delayed int64
	slow, late := 0, 0
	start := phases[0].Start.Unix()
	for s := start; s < phases[len(phases)-1].End.Unix(); s++ {
		rate := 0.0
		for _, p := range phases {
			if s >= p.Start.Unix() && s < p.End.Unix() {
				rate = p.Rate
				break
			}
		}
		cell := series[s]
		if s >= start+10 && cell.ok < rate*0.8 {
			slow++
		} else {
			slow = 0
		}
		if cell.lag > 100 {
			late++
		} else {
			late = 0
		}
		if slow == 5 && behind == 0 {
			behind = s - 4
		}
		if late == 5 && delayed == 0 {
			delayed = s - 4
		}
	}
	return behind, delayed, nil
}

func reviewClient(rep report, usage []sample, path string) (generator, error) {
	var g generator
	var err error
	if g.BehindUnix, g.LagOnsetUnix, err = onset(rep.Phases, path); err != nil {
		return g, err
	}
	for _, p := range rep.Phases {
		g.MaxLagP99MS = max(g.MaxLagP99MS, p.Lag.P99)
	}
	var window [clients]float64
	for i, v := range usage {
		for idx, x := range v.GeneratorCores {
			window[idx] += x
			if i >= 60 {
				window[idx] -= usage[i-60].GeneratorCores[idx]
				avg := window[idx] / 60
				g.MaxCores = max(g.MaxCores, avg)
				if g.BehindUnix == 0 || v.At.Unix() <= g.BehindUnix {
					g.MeasuredBefore = true
					g.MaxBeforeCores = max(g.MaxBeforeCores, avg)
				}
			}
		}
	}
	limit := float64(runtime.NumCPU()) * 0.8
	g.SaturatedAnytime = g.MaxCores > limit || g.MaxLagP99MS > 100
	g.Saturated = g.SaturatedAnytime
	if g.BehindUnix != 0 {
		g.Saturated = g.MaxBeforeCores > limit || (g.LagOnsetUnix > 0 && g.LagOnsetUnix <= g.BehindUnix)
	}
	return g, nil
}

func (t *testbed) quiet(reset bool) error {
	type reading struct {
		At    time.Time
		CPU   float64
		Steps int64
		Quiet bool
	}
	f, err := os.OpenFile(filepath.Join(t.dir, "quiet.jsonl"), os.O_CREATE|os.O_WRONLY|os.O_APPEND, 0600)
	if err != nil {
		return err
	}
	defer f.Close()
	tick := time.NewTicker(15 * time.Second)
	defer tick.Stop()
	var points [4]counters
	var stamps [4]time.Time
	initial := int64(0)
	for _, n := range t.fleet.children {
		initial += n.steps.Load()
	}
	points[0], err = t.resource()
	if err != nil {
		return err
	}
	stamps[0] = time.Now()
	stable := 0
	for i := 1; i <= 120; i++ {
		now := <-tick.C
		current, err := t.resource()
		if err != nil {
			return err
		}
		j := i % 4
		if i >= 4 {
			cores := float64(current.cpu-points[j].cpu) / (100 * now.Sub(stamps[j]).Seconds())
			steps := int64(0)
			for _, w := range t.fleet.children {
				steps += w.steps.Load()
			}
			if steps != initial {
				return fmt.Errorf("undrained step count changed in quiet check")
			}
			if err = t.fleet.health(); err != nil {
				return err
			}
			if reset && i == 8 {
				t.idle = cores
			}
			quiet := (!reset || i >= 8) && cores <= t.idle+math.Max(1, 0.25*t.idle)
			if err = json.NewEncoder(f).Encode(reading{now.UTC(), cores, steps, quiet}); err != nil {
				return err
			}
			if quiet {
				stable++
			} else {
				stable = 0
			}
			if stable == 4 {
				return nil
			}
		}
		points[j] = current
		stamps[j] = now
	}
	return fmt.Errorf("no quiet period in thirty minutes")
}
