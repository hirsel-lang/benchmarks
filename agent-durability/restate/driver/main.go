package main

import (
	"context"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"log"
	"net"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"sync"
	"time"
)

const reference = "33562bede4b87316611bc4f825ac9ac840c342bfcf5d66c4929d869f3dd1b8f9"
const clients = 3

type settings struct {
	Parent, Child, Driver, Restate string
	Parents, Branches, Group       int
	Mode, Out, Data, From          string
	Start                          int
	Duration, ProbeWarmup          time.Duration
}

type build struct {
	Reference                                         string
	Loadgen, Parent, Child, Coordinator               string
	Parents, Branches, Generators, LogicalCPUs, Group int
	Host                                              string
	Peer                                              peerFiles `json:",omitzero"`
}

func digest(path string) (string, error) {
	file, err := os.Open(path)
	if err != nil {
		return "", err
	}
	defer file.Close()
	h := sha256.New()
	if _, err = io.Copy(h, file); err != nil {
		return "", err
	}
	return fmt.Sprintf("%x", h.Sum(nil)), nil
}
func (cfg settings) pin() (build, error) {
	host, err := os.Hostname()
	if err != nil {
		return build{}, err
	}
	b := build{Reference: reference, Parents: cfg.Parents, Branches: cfg.Branches, Generators: clients, LogicalCPUs: runtime.NumCPU(), Host: host, Group: cfg.Group}
	files := map[*string]string{&b.Loadgen: cfg.Driver, &b.Coordinator: "/proc/self/exe"}
	if cfg.Restate == "" {
		files[&b.Parent], files[&b.Child] = cfg.Parent, cfg.Child
	} else {
		files[&b.Peer.Node] = filepath.Join(cfg.Restate, "node")
		files[&b.Peer.Server] = filepath.Join(cfg.Restate, "restate-server")
		files[&b.Peer.App] = filepath.Join(cfg.Restate, "dist/app.js")
		files[&b.Peer.Bench] = filepath.Join(cfg.Restate, "dist/bench.js")
	}
	for dst, bin := range files {
		if *dst, err = digest(bin); err != nil {
			return build{}, err
		}
	}
	return b, nil
}
func read(path string, obj any) error {
	data, err := os.ReadFile(path)
	if err != nil {
		return err
	}
	return json.Unmarshal(data, obj)
}
func write(path string, obj any) error {
	b, err := json.MarshalIndent(obj, "", "  ")
	if err != nil {
		return err
	}
	if err = os.WriteFile(path+".tmp", append(b, '\n'), 0600); err != nil {
		return err
	}
	return os.Rename(path+".tmp", path)
}
func main() {
	var cfg settings
	flag.StringVar(&cfg.Parent, "parent", "./worker", "Hirsel parent executable")
	flag.StringVar(&cfg.Child, "child", "", "branch executable (defaults to parent)")
	flag.StringVar(&cfg.Restate, "restate", "", "probe the upstream Restate services in this runtime directory")
	flag.StringVar(&cfg.Driver, "loadgen", "./loadgen", "unmodified upstream load generator")
	flag.IntVar(&cfg.Parents, "parents", 6, "parent processes")
	flag.IntVar(&cfg.Branches, "branches", 12, "child processes (at least eight)")
	flag.IntVar(&cfg.Group, "group", maxGroup, "maximum independent commands per Store worker group (1 to 64)")
	flag.IntVar(&cfg.Start, "rate", 100, "total workflows/s for a probe or first ramp step")
	flag.DurationVar(&cfg.Duration, "duration", 15*time.Second, "measured probe duration")
	flag.DurationVar(&cfg.ProbeWarmup, "probe-warmup", 0, "unmeasured time before a probe")
	flag.StringVar(&cfg.Out, "out", "", "new results directory")
	flag.StringVar(&cfg.Data, "data", "", "new directory for disposable Stores")
	flag.StringVar(&cfg.Mode, "mode", "probe", "probe, peak, s2, low, high or experiment (peak then S2)")
	flag.StringVar(&cfg.From, "peak", "", "path to peak.json from the same setup for s2, low or high")
	flag.Parse()
	if err := bench(cfg); err != nil {
		log.Fatal(err)
	}
}
func bench(cfg settings) error {
	if cfg.Group < 1 || cfg.Group > maxGroup || cfg.ProbeWarmup < 0 {
		return errors.New("need -group in 1..64 and nonnegative -probe-warmup")
	}
	if cfg.Parents < 1 || cfg.Branches < width || cfg.Duration < time.Second || cfg.Start < 1 ||
		cfg.Out == "" || cfg.Data == "" || flag.NArg() != 0 {
		return errors.New("need -out, -data, positive rates and duration, at least one parent and eight branches")
	}
	paths := []*string{&cfg.Driver, &cfg.Out, &cfg.Data}
	protocol := "HTTP /w/fanoutRemote, DBOS wire format only"
	if cfg.Restate == "" {
		if cfg.Child == "" {
			cfg.Child = cfg.Parent
		}
		paths = append(paths, &cfg.Parent, &cfg.Child)
	} else {
		if cfg.Mode != "probe" || cfg.Child != "" || cfg.Parent != "./worker" || cfg.Group != maxGroup {
			return errors.New("-restate is a probe target and does not take Store worker settings")
		}
		cfg.Parent, cfg.Group = "", 0
		paths = append(paths, &cfg.Restate)
		protocol = "HTTP/2 Restate W/fanoutRemote, per-request scope"
	}
	for _, p := range paths {
		path, err := filepath.Abs(*p)
		if err != nil {
			return err
		}
		*p = path
	}
	if cfg.Out == cfg.Data || strings.HasPrefix(cfg.Data, cfg.Out+"/") || strings.HasPrefix(cfg.Out, cfg.Data+"/") {
		return errors.New("keep receipts separate from Stores")
	}
	b, err := cfg.pin()
	if err != nil {
		return err
	}
	peak := capacity{Build: b}
	switch cfg.Mode {
	case "probe", "peak", "experiment":
	case "s2", "low", "high":
		if err := read(cfg.From, &peak); err != nil {
			return err
		}
		if peak.Build != b || !peak.valid() {
			return errors.New("no passing ten-minute point from this build and host")
		}
	default:
		return errors.New("unknown mode")
	}
	for _, p := range []string{cfg.Out, cfg.Data} {
		if err = os.Mkdir(p, 0700); err != nil {
			return err
		}
	}
	if err = write(filepath.Join(cfg.Out, "manifest.json"), map[string]any{
		"build": b, "settings": cfg, "started": time.Now().UTC(), "go": runtime.Version(),
		"protocol": protocol,
	}); err != nil {
		return err
	}
	if cfg.Mode == "experiment" {
		if err = run(cfg, "peak", &peak); err != nil {
			return err
		}
		return run(cfg, "s2", &peak)
	}
	return run(cfg, cfg.Mode, &peak)
}

type testbed struct {
	cfg        settings
	fleet      *fleet
	dir, state string
	target     []string
	pids       []int
	idle       float64
	limit      float64
}

func run(cfg settings, mode string, peak *capacity) (err error) {
	d := filepath.Join(cfg.Out, mode)
	if err = os.Mkdir(d, 0700); err != nil {
		return err
	}
	logFile, err := os.Create(filepath.Join(d, "workers.log"))
	if err != nil {
		return err
	}
	defer logFile.Close()
	state := filepath.Join(cfg.Data, mode)
	if cfg.Restate != "" {
		return probeRestate(cfg, d, state, logFile)
	}
	f, err := newFleet(cfg, state, logFile)
	if err != nil {
		return err
	}
	defer func() { err = errors.Join(err, f.close()) }()
	listener, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		return err
	}
	server := http.Server{Handler: f, ReadHeaderTimeout: 5 * time.Second}
	go server.Serve(listener)
	defer server.Close()
	t := testbed{cfg: cfg, dir: d, state: state, fleet: f, limit: peak.LimitMS,
		target: []string{"--system", "dbos", "--dbos-url", "http://" + listener.Addr().String()}}
	for _, worker := range f.all() {
		t.pids = append(t.pids, worker.cmd.Process.Pid)
	}
	log.Printf("%s ready with %d parents and %d branches", mode, cfg.Parents, cfg.Branches)
	if mode != "probe" {
		if err = t.quiet(true); err != nil {
			return err
		}
	}
	switch mode {
	case "probe":
		t.limit = 1000
		_, err = t.point("probe", cfg.Start, cfg.ProbeWarmup, cfg.Duration, 1)
	case "peak":
		err = t.search(peak)
	case "s2", "low", "high":
		rate, n, duration := 100, 1, 5*time.Minute
		if mode == "s2" {
			rate, n, duration = percent(peak.Rate, 70), 8, 15*time.Minute
		}
		if mode == "high" {
			rate = percent(peak.Rate, 75)
		}
		var row result
		row, err = t.point(mode, rate, time.Minute, duration, n)
		if err == nil {
			err = write(filepath.Join(d, "result.json"), row)
		}
	}
	if err != nil {
		return err
	}
	if err = server.Shutdown(context.Background()); err != nil {
		return err
	}
	joined, counts := f.counters()
	if err = f.verify(joined); err != nil {
		return err
	}
	return write(filepath.Join(d, "retention.json"), map[string]any{"joins": joined, "steps_per_worker": counts, "verified": true})
}

type phase struct {
	Name                                    string
	Measured                                bool
	Seconds                                 float64 `json:"planned_s"`
	Start, End                              time.Time
	Scheduled, OK, Failed, Retries, Dropped int64
	Rate                                    float64 `json:"offered_rate"`
	Throughput                              float64
	Latency                                 metrics
	Instance                                map[string]float64 `json:"instance_p99_ms"`
	Lag                                     metrics            `json:"send_lag"`
	Source                                  string             `json:"latency_source"`
}
type metrics struct {
	P50   float64 `json:"p50_ms"`
	P99   float64 `json:"p99_ms"`
	P999  float64 `json:"p999_ms"`
	Max   float64 `json:"max_ms"`
	Count int64
}
type report struct {
	Workload   string
	Instances  []string
	Phases     []phase
	Unfinished int64
}
type result struct {
	Name              string
	Rate              int
	DurationS         float64
	LimitMS           float64
	Pass              bool
	Verified          bool
	StepCounts        []int64
	Parents, Children work
	Joined            int64 `json:",omitempty"`
	Windows           []window
	Client            generator
}
type window struct {
	phase
	WorstP99 float64
	Pass     bool
}

func classify(p phase, limit float64) window {
	w := window{phase: p}
	for _, v := range p.Instance {
		w.WorstP99 = max(w.WorstP99, v)
	}
	w.Pass = p.Scheduled > 0 && p.OK == p.Scheduled && p.Failed == 0 && p.Dropped == 0 &&
		p.Latency.Count == p.OK && p.Source == "exact" && len(p.Instance) == clients &&
		w.WorstP99 > 0 && w.WorstP99 <= limit
	return w
}

// An interrupted generator can still report the full planned duration.
// Check each stream before crediting a hold or merging its latencies.
func complete(phases []phase, n int, duration time.Duration) bool {
	count := 0
	for _, p := range phases {
		if !p.Measured {
			continue
		}
		if p.End.Sub(p.Start) < duration || p.Seconds != duration.Seconds() {
			return false
		}
		count++
	}
	return count == n
}
func (t *testbed) point(name string, rate int, warmup, duration time.Duration, n int) (result, error) {
	dir := filepath.Join(t.dir, name)
	r := result{Name: name, Rate: rate, LimitMS: t.limit, DurationS: duration.Seconds() * float64(n)}
	if err := os.Mkdir(dir, 0700); err != nil {
		return r, err
	}
	log.Printf("starting %s at %d/s for %s plus %s warmup", name, rate, duration*time.Duration(n), warmup)
	var joined int64
	var initial []int64
	var parents, children work
	if t.fleet != nil {
		joined, initial = t.fleet.counters()
		parents, children = activity(t.fleet.parents), activity(t.fleet.children)
	}
	var jobs [clients]*exec.Cmd
	var args []string
	drain := "60s"
	if name == "s2" || name == "low" || name == "high" {
		drain = "300s"
	}
	rates := make([]string, n)
	for i := range rates {
		rates[i] = fmt.Sprintf("%.3f", float64(rate)/clients)
	}
	for i := range clients {
		id := fmt.Sprintf("lg%d", i)
		dst := filepath.Join(dir, id)
		lf, err := os.Create(dst + ".log")
		if err != nil {
			return r, err
		}
		defer lf.Close()
		args = append(args, dst)
		params := append([]string{"run"}, t.target...)
		params = append(params,
			"--workload", "w4", "--run-id", name, "--instance", id, "--seed", "1",
			"--rate", strings.Join(rates, ","), "--warmup", warmup.String(), "--duration", duration.String(),
			"--arrivals", "poisson", "--drain", drain, "--request-log", "--out", dst)
		cmd := exec.Command(t.cfg.Driver, params...)
		cmd.Stdout = lf
		cmd.Stderr = lf
		jobs[i] = cmd
	}
	var wg sync.WaitGroup
	var failures [clients]error
	all := make(chan struct{})
	for i, job := range jobs {
		if err := job.Start(); err != nil {
			failures[i] = err
			continue
		}
		wg.Add(1)
		go func() { defer wg.Done(); failures[i] = job.Wait() }()
	}
	go func() { wg.Wait(); close(all) }()
	usage, monitorErr := t.monitor(dir, jobs, all)
	<-all
	if err := errors.Join(append(failures[:], monitorErr)...); err != nil {
		return r, fmt.Errorf("load generator: %w", err)
	}
	if t.fleet != nil {
		if err := t.fleet.drained(); err != nil {
			return r, err
		}
	}
	for _, path := range args {
		var data report
		if err := read(filepath.Join(path, "summary.json"), &data); err != nil {
			return r, err
		}
		if !complete(data.Phases, n, duration) {
			return r, fmt.Errorf("incomplete generator interval in %s", path)
		}
	}
	dst := filepath.Join(dir, "merged")
	merge := exec.Command(t.cfg.Driver, append([]string{"report", "--out", dst}, args...)...)
	data, err := merge.CombinedOutput()
	if err != nil {
		return r, fmt.Errorf("report: %v: %s", err, data)
	}
	var rep report
	if err = read(filepath.Join(dst, "report.json"), &rep); err != nil {
		return r, err
	}
	if rep.Workload != "w4" || len(rep.Instances) != clients || len(rep.Phases) == 0 {
		return r, errors.New("incomplete upstream report")
	}
	if r.Client, err = reviewClient(rep, usage, filepath.Join(dst, "intervals.csv")); err != nil {
		return r, err
	}
	r.Pass = rep.Unfinished == 0 && !r.Client.Saturated
	var successful, failed int64
	for _, p := range rep.Phases {
		successful += p.OK
		failed += p.Failed
		if !p.Measured {
			continue
		}
		if p.Seconds != duration.Seconds() || p.Rate < float64(rate)-0.0015 || p.Rate > float64(rate)+0.0015 {
			return r, errors.New("incorrect upstream phase")
		}
		w := classify(p, t.limit)
		r.Windows = append(r.Windows, w)
		r.Pass = r.Pass && w.Pass
		log.Printf("%s/%s offered %d/s ok %d/%d p50 %.2f p99 %.2f worst p99 %.2f ms pass=%t",
			name, p.Name, rate, p.OK, p.Scheduled, p.Latency.P50, p.Latency.P99, w.WorstP99, w.Pass)
	}
	if t.fleet == nil {
		return scoreRestate(t.dir, dir, r, successful, n)
	}
	after, steps := t.fleet.counters()
	r.Parents = activity(t.fleet.parents).since(parents)
	r.Children = activity(t.fleet.children).since(children)
	r.Joined = after - joined
	count := int64(0)
	for i := range steps {
		steps[i] -= initial[i]
		count += steps[i]
	}
	r.StepCounts = steps
	r.Verified = r.Joined >= successful && r.Joined <= successful+failed+rep.Unfinished && count == r.Joined*width*depth && len(r.Windows) == n
	if r.Joined != successful {
		r.Pass = false
	}
	r.Pass = r.Pass && r.Verified
	if err = write(filepath.Join(dir, "evaluation.json"), r); err != nil {
		return r, err
	}
	if !r.Verified || r.Client.Saturated {
		return r, fmt.Errorf("invalid measurement %s, joins=%d successes=%d steps=%d saturated=%t", name, r.Joined, successful, count, r.Client.Saturated)
	}
	return r, nil
}
