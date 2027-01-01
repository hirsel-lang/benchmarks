package main

import (
	"bufio"
	"encoding/json"
	"errors"
	"fmt"
	"hash/fnv"
	"io"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"time"
)

const width = 8
const depth = 3

var validID = regexp.MustCompile(`^[A-Za-z0-9_-]{1,96}$`)

type worker struct {
	cmd    *exec.Cmd
	input  io.WriteCloser
	output *bufio.Scanner
	mu     sync.Mutex
	steps  atomic.Int64
}

func startWorker(path, dir string, log io.Writer) (*worker, []string, error) {
	if err := os.MkdirAll(dir, 0700); err != nil {
		return nil, nil, err
	}
	cmd := exec.Command(path)
	cmd.Dir = dir
	cmd.Stderr = log
	cmd.Env = []string{"LANG=C"}
	in, err := cmd.StdinPipe()
	if err != nil {
		return nil, nil, err
	}
	out, err := cmd.StdoutPipe()
	if err != nil {
		return nil, nil, err
	}
	w := &worker{cmd: cmd, input: in, output: bufio.NewScanner(out)}
	if err = cmd.Start(); err != nil {
		return nil, nil, err
	}
	var recover []string
	for w.output.Scan() {
		text := w.output.Text()
		if text == "READY" {
			return w, recover, nil
		}
		id, ok := strings.CutPrefix(text, "RECOVER ")
		if !ok || !validID.MatchString(id) {
			break
		}
		recover = append(recover, id)
	}
	return nil, nil, fmt.Errorf("%s refused startup %q: %v", dir, w.output.Text(), w.close())
}
func (w *worker) exchange(request string) (string, error) {
	w.mu.Lock()
	defer w.mu.Unlock()
	if _, err := io.WriteString(w.input, request+"\n"); err != nil {
		return "", err
	}
	if w.output.Scan() {
		return w.output.Text(), nil
	}
	if err := w.output.Err(); err != nil {
		return "", err
	}
	return "", io.ErrUnexpectedEOF
}
func (w *worker) close() error {
	_ = w.input.Close()
	return w.cmd.Wait()
}

type request struct {
	ready  chan struct{}
	values []string
	err    error
}
type fleet struct {
	parents, children []*worker
	mu                sync.Mutex
	active            map[string]*request
	failed            error
	joins             atomic.Int64
}

func (f *fleet) close() error {
	var errs []error
	for _, w := range f.all() {
		errs = append(errs, w.close())
	}
	return errors.Join(errs...)
}
func (f *fleet) all() []*worker {
	return append(append([]*worker{}, f.parents...), f.children...)
}
func (f *fleet) counters() (int64, []int64) {
	counts := make([]int64, len(f.children))
	for i, w := range f.children {
		counts[i] = w.steps.Load()
	}
	return f.joins.Load(), counts
}
func (f *fleet) drained() error {
	f.mu.Lock()
	pending := make([]<-chan struct{}, 0, len(f.active))
	for _, r := range f.active {
		pending = append(pending, r.ready)
	}
	f.mu.Unlock()
	deadline := time.NewTimer(15 * time.Minute)
	defer deadline.Stop()
	for _, done := range pending {
		select {
		case <-done:
		case <-deadline.C:
			return errors.New("workers did not drain")
		}
	}
	return f.health()
}

func (f *fleet) health() error {
	f.mu.Lock()
	defer f.mu.Unlock()
	if f.failed != nil {
		return f.failed
	}
	if len(f.active) != 0 {
		return fmt.Errorf("%d requests outstanding", len(f.active))
	}
	return nil
}
func newFleet(cfg settings, dir string, log io.Writer) (*fleet, error) {
	f := &fleet{active: map[string]*request{}}
	var resume []string
	for i := 0; i < cfg.Parents+cfg.Branches; i++ {
		parent := i < cfg.Parents
		bin, label := cfg.Parent, fmt.Sprintf("parent-%02d", i)
		if !parent {
			bin, label = cfg.Child, fmt.Sprintf("branch-%02d", i-cfg.Parents)
		}
		w, ids, err := startWorker(bin, filepath.Join(dir, label), log)
		if err != nil {
			_ = f.close()
			return nil, err
		}
		if parent {
			f.parents = append(f.parents, w)
			resume = append(resume, ids...)
		} else {
			f.children = append(f.children, w)
			if len(ids) > 0 {
				_ = f.close()
				return nil, errors.New("parent data in a child store")
			}
		}
	}
	for _, id := range resume {
		if _, err := f.process(id); err != nil {
			_ = f.close()
			return nil, err
		}
	}
	return f, nil
}

func shard(id string, n int) int {
	h := fnv.New64a()
	_, _ = h.Write([]byte(id))
	return int(h.Sum64() % uint64(n))
}
func expected(index int) string {
	head := "step-" + strconv.Itoa(index) + ":"
	return head + strings.Repeat("x", 128-len(head))
}
func decodeJoin(reply string) ([]string, error) {
	values, ok := strings.CutPrefix(reply, "DONE ")
	parts := strings.Split(values, " ")
	if !ok || len(parts) != width {
		return nil, fmt.Errorf("malformed join %q", reply)
	}
	for i, v := range parts {
		if v != expected(i) {
			return nil, fmt.Errorf("corrupt result at index %d", i)
		}
	}
	return parts, nil
}
func (w *worker) child(id string, index int) (string, error) {
	reply, err := w.exchange("C " + id + " " + strconv.Itoa(index))
	if err != nil {
		return "", err
	}
	fields := strings.Split(reply, " ")
	if len(fields) != 3 || fields[0] != "OK" || fields[2] != expected(index) {
		return "", fmt.Errorf("branch %d returned %q", index, reply)
	}
	n, err := strconv.Atoi(fields[1])
	if err != nil || n < 0 || n > depth {
		return "", fmt.Errorf("invalid step count %q", reply)
	}
	w.steps.Add(int64(n))
	return fields[2], nil
}
func (f *fleet) execute(id string) ([]string, error) {
	parent := f.parents[shard(id, len(f.parents))]
	reply, err := parent.exchange("A " + id)
	if err != nil {
		return nil, fmt.Errorf("accept %s: %w", id, err)
	}
	if reply != "DISPATCH" {
		return decodeJoin(reply)
	}
	var results [width]string
	var errs [width]error
	var group sync.WaitGroup
	start := shard(id, len(f.children))
	for i := range width {
		group.Add(1)
		go func() {
			defer group.Done()
			results[i], errs[i] = f.children[(start+i)%len(f.children)].child(id, i)
		}()
	}
	group.Wait()
	if err = errors.Join(errs[:]...); err != nil {
		return nil, fmt.Errorf("child of %s: %w", id, err)
	}
	reply, err = parent.exchange("J " + id + " " + strings.Join(results[:], " "))
	if err != nil {
		return nil, fmt.Errorf("join %s: %w", id, err)
	}
	values, err := decodeJoin(reply)
	if err == nil {
		f.joins.Add(1)
	}
	return values, err
}

func (f *fleet) process(id string) ([]string, error) {
	f.mu.Lock()
	if f.failed != nil {
		err := f.failed
		f.mu.Unlock()
		return nil, err
	}
	if r := f.active[id]; r != nil {
		f.mu.Unlock()
		<-r.ready
		return r.values, r.err
	}
	r := &request{ready: make(chan struct{})}
	f.active[id] = r
	f.mu.Unlock()
	r.values, r.err = f.execute(id)
	f.mu.Lock()
	if r.err != nil && f.failed == nil {
		f.failed = r.err
		fmt.Fprintln(os.Stderr, "worker failure:", r.err)
	}
	delete(f.active, id)
	close(r.ready)
	f.mu.Unlock()
	return r.values, r.err
}
func (f *fleet) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	if r.Method != "POST" || r.URL.Path != "/w/fanoutRemote" {
		http.NotFound(w, r)
		return
	}
	id := r.Header.Get("Idempotency-Key")
	if !validID.MatchString(id) {
		http.Error(w, "invalid request id", 400)
		return
	}
	values, err := f.process(id)
	if err != nil {
		http.Error(w, "worker failed", 422)
		return
	}
	w.Header().Set("Content-Type", "application/json")
	_ = json.NewEncoder(w).Encode(values)
}
func (f *fleet) verify(total int64) error {
	if err := f.health(); err != nil {
		return err
	}
	var joined, branches, executed int64
	for i, w := range f.all() {
		line, err := w.exchange("AUDIT")
		if err != nil {
			return err
		}
		var pending, j, b, s int64
		n, err := fmt.Sscanf(line, "COUNTS %d %d %d %d", &pending, &j, &b, &s)
		if n != 4 || err != nil || pending != 0 || j < 0 || b < 0 || s != b*depth || (i < len(f.parents) && b != 0) || (i >= len(f.parents) && j != 0) {
			return fmt.Errorf("invalid persisted rows on worker %d: %s", i, line)
		}
		joined += j
		branches += b
		executed += s
	}
	if joined != total || branches != total*width || executed != total*width*depth {
		return fmt.Errorf("expected %d complete workflows, got %d joins, %d children and %d steps", total, joined, branches, executed)
	}
	return nil
}
